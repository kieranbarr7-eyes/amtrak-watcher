# =============================================================================
#  amtrak-watcher  —  config.py
#  Edit every value in this file before running main.py
# =============================================================================

# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------
ORIGIN      = "NYP"          # Amtrak station code  (New York Penn)
DESTINATION = "PHL"          # Amtrak station code  (Philadelphia)
TRAIN_NUMBER = "193"          # Train number as a string, e.g. "193"
TRAVEL_DATE  = "2026-03-17"  # ISO format: YYYY-MM-DD

# Number of adult passengers to search for
NUM_PASSENGERS = 1

# ---------------------------------------------------------------------------
# Price alert
# ---------------------------------------------------------------------------
# Alert fires when price drops BELOW this dollar amount
PRICE_THRESHOLD = 67   # USD

# Alert also fires when price drops by this % vs previous reading
PRICE_DROP_PCT  = 10.0    # percent  (10 = 10 %)

# ---------------------------------------------------------------------------
# Polling schedule
# ---------------------------------------------------------------------------
POLL_INTERVAL_SECONDS = 120    # base interval: 2 minutes
POLL_JITTER_SECONDS   = 20     # ± random jitter added to each interval

# How long to silence repeat alerts after one fires (seconds)
ALERT_BACKOFF_SECONDS = 900    # 15 minutes

# ---------------------------------------------------------------------------
# Telegram  (push alerts)
#   1. Message @BotFather on Telegram → /newbot → copy the token it gives you
#   2. Start a chat with your new bot, then open:
#      https://api.telegram.org/bot<TOKEN>/getUpdates
#      and copy the "id" value from the "chat" object — that is your chat ID
# ---------------------------------------------------------------------------
TELEGRAM_BOT_TOKEN = "8646397228:AAFK2T4XHdwbfP0WVIWGKhrkF4GOXs27PiQ"
TELEGRAM_CHAT_ID   = "8784866075"

# ---------------------------------------------------------------------------
# SMTP  (email alerts)
#   For Gmail: enable "App Passwords" in your Google account and use that
#   16-char password here.  host="smtp.gmail.com", port=587
# ---------------------------------------------------------------------------
SMTP_HOST      = "smtp.gmail.com"
SMTP_PORT      = 587
SMTP_SENDER    = "kieranbarr7@gmail.com"
SMTP_RECIPIENT = "kieranbarr7@gmail.com"
SMTP_PASSWORD  = ""

# ---------------------------------------------------------------------------
# SQLite database path
# ---------------------------------------------------------------------------
DB_PATH = "prices.db"

# ---------------------------------------------------------------------------
# Playwright / browser options
# ---------------------------------------------------------------------------
# Set HEADLESS = False temporarily to watch the browser & debug selectors
HEADLESS = True

# Milliseconds to wait for the Amtrak results page to finish loading
PAGE_LOAD_TIMEOUT_MS = 60_000   # 60 s

# Path where debug screenshots are saved when a scrape fails
DEBUG_SCREENSHOT_DIR = "debug_screenshots"
