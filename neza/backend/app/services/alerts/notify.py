"""Alert dispatch: email (SMTP) + Telegram.

Alerts are best-effort and never block or crash the trading loop — an
unconfigured or failing channel is skipped and logged.
"""
from __future__ import annotations

import logging
import smtplib
from email.mime.text import MIMEText

import httpx

from ...config import get_settings

logger = logging.getLogger("neza.alerts")


def notify(event: str, message: str) -> None:
    settings = get_settings()
    _notify_email(settings, event, message)
    _notify_telegram(settings, event, message)


def _notify_email(settings, event: str, message: str) -> None:
    if not (settings.smtp_host and settings.alert_email_to):
        logger.info("email alert skipped (unconfigured): %s", event)
        return
    try:
        msg = MIMEText(f"[Neza] {event}\n\n{message}")
        msg["Subject"] = f"[Neza] {event}"
        msg["From"] = settings.smtp_user or settings.alert_email_to
        msg["To"] = settings.alert_email_to
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=10) as server:
            if settings.smtp_user:
                server.starttls()
                server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(msg)
    except Exception as exc:  # noqa: BLE001
        logger.warning("email alert failed: %s", exc)


def _notify_telegram(settings, event: str, message: str) -> None:
    if not (settings.telegram_bot_token and settings.telegram_chat_id):
        logger.info("telegram alert skipped (unconfigured): %s", event)
        return
    try:
        httpx.post(
            f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage",
            json={"chat_id": settings.telegram_chat_id, "text": f"[Neza] {event}\n{message}"},
            timeout=10.0,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("telegram alert failed: %s", exc)