"""
test_alerts.py — Standalone smoke-test for Telegram and SMTP email alerts.

Run this directly to verify credentials without touching the scraper:

    python test_alerts.py

Uses fake prices ($30.00 current, $40.00 previous) that satisfy both alert
conditions so both channels are always exercised regardless of what threshold
is set in config.py.

Calls alerts._fire_alerts() directly so backoff state and threshold values
are bypassed entirely — this is a pure credential / connectivity test.
"""

import logging
import sys

# ── Logging — write to stdout so the terminal shows everything clearly ────────
logging.basicConfig(
    level=logging.DEBUG,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    datefmt="%H:%M:%S",
    stream=sys.stdout,
)
log = logging.getLogger("test_alerts")

# ── Config pre-flight check ───────────────────────────────────────────────────
import config  # noqa: E402  (import after logging is configured)

log.info("=" * 60)
log.info("amtrak-watcher  —  alert smoke-test")
log.info("=" * 60)
log.info("Route        : %s → %s  (Train %s)", config.ORIGIN, config.DESTINATION, config.TRAIN_NUMBER)
log.info("Date         : %s", config.TRAVEL_DATE)
log.info("")
log.info("Telegram bot : %s", config.TELEGRAM_BOT_TOKEN[:12] + "…" if config.TELEGRAM_BOT_TOKEN else "(not set)")
log.info("Telegram chat: %s", config.TELEGRAM_CHAT_ID or "(not set)")
log.info("SMTP host    : %s", config.SMTP_HOST)
log.info("SMTP sender  : %s", config.SMTP_SENDER)
log.info("SMTP recip   : %s", config.SMTP_RECIPIENT)
log.info("")

# ── Detect missing credentials before attempting a send ──────────────────────
_warnings: list[str] = []

if not config.TELEGRAM_BOT_TOKEN.strip():
    _warnings.append("TELEGRAM_BOT_TOKEN is blank — Telegram alert will fail.")
if not config.TELEGRAM_CHAT_ID.strip():
    _warnings.append("TELEGRAM_CHAT_ID is blank — Telegram alert will fail.")
if "@" in config.SMTP_HOST:
    _warnings.append(
        f"SMTP_HOST looks like an email address ({config.SMTP_HOST!r}). "
        "It must be the server hostname, e.g. 'smtp.gmail.com'."
    )

for w in _warnings:
    log.warning("⚠️  %s", w)
if _warnings:
    log.info("")

# ── Import alert internals ─────────────────────────────────────────────────────
from alerts import _fire_alerts  # noqa: E402

# ── Fire both channels with test prices ───────────────────────────────────────
FAKE_CURRENT  = 30.00
FAKE_PREVIOUS = 40.00
FAKE_REASON   = (
    f"TEST ALERT — price ${FAKE_CURRENT:.2f} is below threshold "
    f"${config.PRICE_THRESHOLD:.2f} AND dropped 25.0% "
    f"from ${FAKE_PREVIOUS:.2f} → ${FAKE_CURRENT:.2f}"
)

log.info("Firing test alert with current=$%.2f  previous=$%.2f …", FAKE_CURRENT, FAKE_PREVIOUS)
log.info("")

_fire_alerts(FAKE_CURRENT, FAKE_PREVIOUS, FAKE_REASON)

log.info("")
log.info("Done.  Check your Telegram app and inbox.")
