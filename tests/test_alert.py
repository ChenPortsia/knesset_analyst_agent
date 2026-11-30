"""Admin alerts: Telegram and email when configured; a failed send never raises."""

import httpx

from knesset import alert
from knesset.config import settings


def configure(monkeypatch, **env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    settings.cache_clear()


def test_nothing_configured_sends_nothing(monkeypatch):
    configure(monkeypatch, ALERT_TELEGRAM_TOKEN="", ALERT_SMTP_HOST="")
    assert alert.send("s", "b") == []


def test_telegram_and_email(monkeypatch):
    configure(monkeypatch, ALERT_TELEGRAM_TOKEN="tok", ALERT_TELEGRAM_CHAT_ID="42",
              ALERT_SMTP_HOST="smtp.test", ALERT_SMTP_USER="u", ALERT_SMTP_PASSWORD="p",
              ALERT_EMAIL_TO="admin@test")  # fmt: skip
    posts, mails = [], []

    def post(url, data, timeout):
        posts.append((url, data))
        return httpx.Response(200, request=httpx.Request("POST", url))

    class SMTP:
        def __init__(self, host, port, timeout):
            self.host = host

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def starttls(self):
            pass

        def login(self, user, password):
            assert (user, password) == ("u", "p")

        def send_message(self, msg):
            mails.append(msg)

    monkeypatch.setattr(alert.httpx, "post", post)
    monkeypatch.setattr(alert.smtplib, "SMTP", SMTP)
    assert alert.send("daily failed", "extract: failed") == ["telegram", "email"]
    assert posts[0][0].endswith("/bottok/sendMessage") and posts[0][1]["chat_id"] == "42"
    assert "extract: failed" in posts[0][1]["text"]
    assert mails[0]["Subject"] == "daily failed" and mails[0]["To"] == "admin@test"
    configure(monkeypatch, ALERT_TELEGRAM_TOKEN="", ALERT_SMTP_PORT="465")
    monkeypatch.setattr(alert.smtplib, "SMTP_SSL", SMTP)  # port 465: TLS, no STARTTLS
    assert alert.send("s", "b") == ["email"]


def test_a_failed_send_does_not_raise(monkeypatch):
    configure(monkeypatch, ALERT_TELEGRAM_TOKEN="tok", ALERT_TELEGRAM_CHAT_ID="42",
              ALERT_SMTP_HOST="")  # fmt: skip

    def down(*a, **k):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(alert.httpx, "post", down)
    assert alert.send("s", "b") == []
