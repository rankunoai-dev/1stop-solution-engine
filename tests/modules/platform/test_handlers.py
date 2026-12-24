"""Unit tests for built-in platform job handlers and worker startup wiring."""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import SecretStr

from src.modules.platform import jobs
from src.modules.platform.handlers import (
    DEFAULT_WORKER_KINDS,
    SEND_LOGIN_EMAIL_KIND,
    SPEND_ALERT_KIND,
    WEEKLY_SYNC_KIND,
    _handle_send_login_email,
    _handle_spend_alert,
    _handle_weekly_sync,
    register_all_handlers,
    register_handlers,
)


def _fake_settings(
    *,
    smtp_user: str | None = "bot@rankuno.com",
    smtp_password: str | None = "fake-pw",  # noqa: S107
):
    s = MagicMock()
    s.smtp_host = "smtp.gmail.com"
    s.smtp_port = 587
    s.smtp_user = smtp_user
    s.smtp_password = SecretStr(smtp_password) if smtp_password is not None else None
    s.smtp_from = "no-reply@rankuno.com"
    return s


def _fake_tx(conn: AsyncMock):
    @asynccontextmanager
    async def _ctx():
        yield conn

    return _ctx


class TestHandlerRegistration:
    def setup_method(self) -> None:
        jobs.clear_handlers()

    def teardown_method(self) -> None:
        jobs.clear_handlers()

    def test_register_handlers_registers_platform_kinds(self) -> None:
        register_handlers()
        assert SEND_LOGIN_EMAIL_KIND in jobs._HANDLERS
        assert SPEND_ALERT_KIND in jobs._HANDLERS
        assert WEEKLY_SYNC_KIND in jobs._HANDLERS

    def test_register_all_handlers_covers_default_worker_kinds(self) -> None:
        register_all_handlers()
        for kind in DEFAULT_WORKER_KINDS:
            assert kind in jobs._HANDLERS, f"missing handler for {kind}"


class TestSendLoginEmailHandler:
    async def test_sends_otp_email_idempotently(self) -> None:
        job_id = uuid.uuid4()
        job = jobs.ClaimedJob(
            id=job_id,
            kind=SEND_LOGIN_EMAIL_KIND,
            payload={"email": " Alice@RankUno.com ", "code": "123456"},
            attempts=1,
            max_attempts=3,
        )
        conn = AsyncMock()
        with (
            patch(
                "src.modules.platform.handlers.get_onestop_settings",
                return_value=_fake_settings(),
            ),
            patch("src.modules.platform.handlers.transaction", _fake_tx(conn)),
            patch("src.modules.platform.handlers.mailer.send", new_callable=AsyncMock) as mock_send,
        ):
            await _handle_send_login_email(job)

        mock_send.assert_awaited_once()
        msg = mock_send.call_args.args[1]
        assert msg.to == "alice@rankuno.com"
        assert "123456" in msg.body_text
        assert mock_send.call_args.kwargs["idempotency_key"] == f"login_email:{job_id}"
        assert mock_send.call_args.kwargs["template"] == "login_code"

    async def test_raises_when_payload_missing_fields(self) -> None:
        job = jobs.ClaimedJob(
            id=uuid.uuid4(),
            kind=SEND_LOGIN_EMAIL_KIND,
            payload={"email": "a@rankuno.com"},
            attempts=1,
            max_attempts=3,
        )
        with pytest.raises(ValueError, match="email.*code"):
            await _handle_send_login_email(job)

    async def test_raises_when_smtp_not_configured(self) -> None:
        job = jobs.ClaimedJob(
            id=uuid.uuid4(),
            kind=SEND_LOGIN_EMAIL_KIND,
            payload={"email": "a@rankuno.com", "code": "123456"},
            attempts=1,
            max_attempts=3,
        )
        with (
            patch(
                "src.modules.platform.handlers.get_onestop_settings",
                return_value=_fake_settings(smtp_user=None, smtp_password=None),
            ),
            pytest.raises(RuntimeError, match="SMTP"),
        ):
            await _handle_send_login_email(job)


class TestSpendAlertHandler:
    async def test_notifies_active_admins_when_no_explicit_recipients(self) -> None:
        job_id = uuid.uuid4()
        job = jobs.ClaimedJob(
            id=job_id,
            kind=SPEND_ALERT_KIND,
            payload={"spent_usd": 8.2, "ceiling_usd": 10.0, "period": "month"},
            attempts=1,
            max_attempts=3,
        )
        conn = AsyncMock()
        res = MagicMock()
        res.fetchall.return_value = [("admin1@rankuno.com",), ("admin2@rankuno.com",)]
        conn.execute.return_value = res

        with (
            patch(
                "src.modules.platform.handlers.get_onestop_settings",
                return_value=_fake_settings(),
            ),
            patch("src.modules.platform.handlers.transaction", _fake_tx(conn)),
            patch("src.modules.platform.handlers.mailer.send", new_callable=AsyncMock) as mock_send,
        ):
            await _handle_spend_alert(job)

        assert mock_send.await_count == 2
        keys = [call.kwargs["idempotency_key"] for call in mock_send.call_args_list]
        assert keys == [
            f"spend_alert:{job_id}:admin1@rankuno.com",
            f"spend_alert:{job_id}:admin2@rankuno.com",
        ]


class TestWeeklySyncHandler:
    async def test_enqueues_sync_job_for_each_active_source(self) -> None:
        job_id = uuid.uuid4()
        s1, s2 = uuid.uuid4(), uuid.uuid4()
        job = jobs.ClaimedJob(
            id=job_id,
            kind=WEEKLY_SYNC_KIND,
            payload={},
            attempts=1,
            max_attempts=3,
        )
        conn = AsyncMock()
        res = MagicMock()
        res.fetchall.return_value = [(s1,), (s2,)]
        conn.execute.return_value = res

        with (
            patch("src.modules.platform.handlers.transaction", _fake_tx(conn)),
            patch(
                "src.modules.platform.handlers.jobs.enqueue",
                new_callable=AsyncMock,
                return_value=uuid.uuid4(),
            ) as mock_enqueue,
        ):
            await _handle_weekly_sync(job)

        assert mock_enqueue.await_count == 2
        assert mock_enqueue.call_args_list[0].args[1] == "ingestion.sync_source"
        assert mock_enqueue.call_args_list[0].args[2] == {"source_id": str(s1)}
        assert (
            mock_enqueue.call_args_list[1].kwargs["idempotency_key"] == f"weekly_sync:{job_id}:{s2}"
        )
