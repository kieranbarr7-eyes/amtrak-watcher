"""
alerts.py — Alert logic, Twilio SMS, and SMTP email for amtrak-watcher.

Alert conditions (either triggers a send):
  1. Current price is BELOW config.PRICE_THRESHOLD
  2. Current price dropped MORE THAN config.PRICE_DROP_PCT % vs last reading

After an alert fires the module backs off for ALERT_BACKOFF_SECONDS before
sending another one — prevents spam when the price sits below the threshold
across many consecutive polls.
"""

import logging
import smtplib
import ssl
from datetime import datetime, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests

import config

log = logging.getLogger(__name__)

# Module-level timestamp of the last sent alert (None = never sent)
_last_alert_at: datetime | None = None


# ---------------------------------------------------------------------------
# Public entry-point
# ---------------------------------------------------------------------------

def check_and_alert(current_price: float, last_price: float | None) -> None:
    """
    Evaluate alert conditions and fire if warranted and not in backoff.

    Parameters
    ----------
    current_price : most recent price reading
    last_price    : previous reading from the DB, or None if first poll
    """
    reasons: list[str] = []

    # Condition 1: below absolute threshold
    if current_price < config.PRICE_THRESHOLD:
        reasons.append(
            f"price ${current_price:.2f} is below your threshold of "
            f"${config.PRICE_THRESHOLD:.2f}"
        )

    # Condition 2: percentage drop vs last reading
    if last_price is not None and last_price > 0:
        drop_pct = (last_price - current_price) / last_price * 100
        if drop_pct >= config.PRICE_DROP_PCT:
            reasons.append(
                f"price dropped {drop_pct:.1f}% "
                f"(from ${last_price:.2f} → ${current_price:.2f})"
            )

    if not reasons:
        log.info(
            "No alert triggered. Price=$%.2f, Threshold=$%.2f, LastPrice=%s",
            current_price,
            config.PRICE_THRESHOLD,
            f"${last_price:.2f}" if last_price is not None else "N/A",
        )
        return

    # Check backoff window
    if _in_backoff():
        log.info(
            "Alert condition met (%s) but still in backoff window — skipping.",
            "; ".join(reasons),
        )
        return

    reason_str = " AND ".join(reasons)
    log.info("🚨 Alert triggered: %s", reason_str)
    _fire_alerts(current_price, last_price, reason_str)
    _record_alert_time()


# ---------------------------------------------------------------------------
# Alert dispatch
# ---------------------------------------------------------------------------

def _fire_alerts(
    current_price: float,
    last_price: float | None,
    reason: str,
) -> None:
    subject, body = _build_message(current_price, last_price, reason)

    errors: list[str] = []

    # Telegram push notification
    try:
        _send_telegram(body)
    except Exception as exc:
        errors.append(f"Telegram failed: {exc}")
        log.error("Telegram alert failed: %s", exc)

    # Email via SMTP
    try:
        _send_email(subject, body)
    except Exception as exc:
        errors.append(f"Email failed: {exc}")
        log.error("Email alert failed: %s", exc)

    if not errors:
        log.info("✅ All alerts sent successfully.")
    else:
        log.warning("Some alerts failed: %s", "; ".join(errors))


# ---------------------------------------------------------------------------
# Message builder
# ---------------------------------------------------------------------------

def _build_message(
    current_price: float,
    last_price: float | None,
    reason: str,
) -> tuple[str, str]:
    """Return (subject, body) strings for both SMS and email."""
    last_str = f"${last_price:.2f}" if last_price is not None else "N/A"
    subject = (
        f"[Amtrak Alert] Train {config.TRAIN_NUMBER}  "
        f"{config.ORIGIN}→{config.DESTINATION}  "
        f"${current_price:.2f}"
    )
    body = (
        f"🚂 Amtrak Price Alert\n"
        f"───────────────────────────────\n"
        f"Train  : {config.TRAIN_NUMBER}\n"
        f"Route  : {config.ORIGIN} → {config.DESTINATION}\n"
        f"Date   : {config.TRAVEL_DATE}\n"
        f"───────────────────────────────\n"
        f"Current price : ${current_price:.2f}\n"
        f"Previous price: {last_str}\n"
        f"Threshold     : ${config.PRICE_THRESHOLD:.2f}\n"
        f"───────────────────────────────\n"
        f"Reason : {reason}\n\n"
        f"Book now: https://www.amtrak.com/tickets/departure.html\n"
    )
    return subject, body


# ---------------------------------------------------------------------------
# Telegram push notification
# ---------------------------------------------------------------------------

def _send_telegram(message: str) -> None:
    token   = config.TELEGRAM_BOT_TOKEN.strip()
    chat_id = config.TELEGRAM_CHAT_ID.strip()

    if not token or not chat_id:
        raise ValueError(
            "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must both be set in config.py"
        )

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    resp = requests.post(
        url,
        json={"chat_id": chat_id, "text": message},
        timeout=10,
    )
    resp.raise_for_status()
    log.info("Telegram message sent  chat_id=%s", chat_id)


# ---------------------------------------------------------------------------
# SMTP email
# ---------------------------------------------------------------------------

def _send_email(subject: str, body: str) -> None:
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = config.SMTP_SENDER
    msg["To"] = config.SMTP_RECIPIENT

    # Plain text part
    msg.attach(MIMEText(body, "plain"))

    # HTML part (simple styling for readability)
    html_body = _text_to_html(body)
    msg.attach(MIMEText(html_body, "html"))

    context = ssl.create_default_context()
    with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT) as server:
        server.ehlo()
        server.starttls(context=context)
        server.login(config.SMTP_SENDER, config.SMTP_PASSWORD)
        server.sendmail(
            config.SMTP_SENDER,
            config.SMTP_RECIPIENT,
            msg.as_string(),
        )
    log.info("Email sent to %s", config.SMTP_RECIPIENT)


def _text_to_html(text: str) -> str:
    """Convert the plain-text body to a minimal HTML email."""
    lines = text.splitlines()
    html_lines = []
    for line in lines:
        escaped = (
            line.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
        if line.startswith("───"):
            html_lines.append("<hr style='border:0;border-top:1px solid #ccc;'>")
        elif line.startswith("🚂"):
            html_lines.append(
                f"<h2 style='color:#003087;font-family:Arial,sans-serif;'>{escaped}</h2>"
            )
        elif line.startswith("Book now:"):
            url = line.split("Book now:")[-1].strip()
            html_lines.append(
                f"<p><a href='{url}' style='background:#003087;color:#fff;"
                f"padding:8px 16px;text-decoration:none;border-radius:4px;'>"
                f"Book on Amtrak.com</a></p>"
            )
        elif line.strip():
            html_lines.append(
                f"<p style='font-family:Arial,sans-serif;margin:2px 0;'>{escaped}</p>"
            )
    return (
        "<html><body style='max-width:500px;margin:auto;padding:20px;'>"
        + "\n".join(html_lines)
        + "</body></html>"
    )


# ---------------------------------------------------------------------------
# Backoff helpers
# ---------------------------------------------------------------------------

def _in_backoff() -> bool:
    global _last_alert_at
    if _last_alert_at is None:
        return False
    elapsed = (datetime.now(timezone.utc) - _last_alert_at).total_seconds()
    return elapsed < config.ALERT_BACKOFF_SECONDS


def _record_alert_time() -> None:
    global _last_alert_at
    _last_alert_at = datetime.now(timezone.utc)
