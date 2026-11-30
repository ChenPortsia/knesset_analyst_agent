"""Alerts to the admin: Telegram, email, or both — whichever is configured in .env. A failed
send is logged (never the token or password) and does not raise."""

import smtplib
from email.message import EmailMessage

import httpx

from knesset.config import settings
from knesset.log import log


def send(subject: str, body: str) -> list[str]:
    """Send to every configured channel; returns the channels that worked."""
    s, sent = settings(), []
    if s.alert_telegram_token and s.alert_telegram_chat_id:
        try:
            httpx.post(f"https://api.telegram.org/bot{s.alert_telegram_token}/sendMessage",
                       data={"chat_id": s.alert_telegram_chat_id,
                             "text": f"{subject}\n\n{body}"[:4000]},
                       timeout=15).raise_for_status()  # fmt: skip
            sent.append("telegram")
        except httpx.HTTPError as e:
            log.warning("alert_failed", channel="telegram", error=type(e).__name__)
    if s.alert_smtp_host and s.alert_email_to:
        msg = EmailMessage()
        msg["Subject"], msg["To"] = subject, s.alert_email_to
        msg["From"] = s.alert_email_from or s.alert_smtp_user or s.alert_email_to
        msg.set_content(body)
        ssl = s.alert_smtp_port == 465  # 465: TLS from the start; 587: STARTTLS
        try:
            client = smtplib.SMTP_SSL if ssl else smtplib.SMTP
            with client(s.alert_smtp_host, s.alert_smtp_port, timeout=15) as smtp:
                if not ssl:
                    smtp.starttls()
                if s.alert_smtp_user:
                    smtp.login(s.alert_smtp_user, s.alert_smtp_password)
                smtp.send_message(msg)
            sent.append("email")
        except (OSError, smtplib.SMTPException) as e:  # the server's reply, never the password
            where = f"{s.alert_smtp_host}:{s.alert_smtp_port}"
            log.warning("alert_failed", channel="email", error=type(e).__name__,
                        detail=str(e)[:200], server=where)  # fmt: skip
    if not sent:
        log.warning("alert_not_sent", subject=subject)
    return sent
