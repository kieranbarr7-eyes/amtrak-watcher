"""
main.py — Entry point for amtrak-watcher.

Starts an APScheduler background scheduler that fires a poll job every
POLL_INTERVAL_SECONDS ± POLL_JITTER_SECONDS.

Each job:
  1. Calls poller.fetch_price() to scrape the current coach fare.
  2. Stores the result in SQLite via db.insert_price().
  3. Compares against the previous reading and the threshold via
     alerts.check_and_alert().
  4. Logs the outcome.

Errors inside a single job are caught and logged; the scheduler keeps running.
"""

import logging
import random
import sys
import time

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.interval import IntervalTrigger

import config
import db
import poller
import alerts


# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("amtrak_watcher.log", encoding="utf-8"),
    ],
)

# Quieten noisy third-party loggers
logging.getLogger("apscheduler").setLevel(logging.WARNING)
logging.getLogger("twilio").setLevel(logging.WARNING)
logging.getLogger("playwright").setLevel(logging.WARNING)

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Poll job
# ---------------------------------------------------------------------------

def poll_job() -> None:
    """Single polling cycle — safe to call manually for testing."""
    log.info(
        "─── Poll starting  train=%s  %s→%s  date=%s ───",
        config.TRAIN_NUMBER,
        config.ORIGIN,
        config.DESTINATION,
        config.TRAVEL_DATE,
    )

    # 1. Fetch price from Amtrak
    try:
        current_price = poller.fetch_price()
    except Exception as exc:
        log.error("Price fetch failed (skipping this interval): %s", exc)
        return

    # 2. Retrieve last stored price before writing the new one
    last_price = db.get_last_price(
        config.TRAIN_NUMBER,
        config.ORIGIN,
        config.DESTINATION,
        config.TRAVEL_DATE,
    )

    # 3. Persist new reading
    db.insert_price(
        config.TRAIN_NUMBER,
        config.ORIGIN,
        config.DESTINATION,
        config.TRAVEL_DATE,
        current_price,
    )

    # 4. Evaluate alert conditions
    try:
        alerts.check_and_alert(current_price, last_price)
    except Exception as exc:
        log.error("Alert dispatch encountered an error: %s", exc)

    log.info(
        "─── Poll complete  current=$%.2f  previous=%s ───",
        current_price,
        f"${last_price:.2f}" if last_price is not None else "N/A",
    )


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------

def _jittered_seconds() -> int:
    """Base interval ± random jitter, minimum 30 s."""
    jitter = random.randint(-config.POLL_JITTER_SECONDS, config.POLL_JITTER_SECONDS)
    return max(30, config.POLL_INTERVAL_SECONDS + jitter)


def main() -> None:
    log.info("=" * 60)
    log.info("amtrak-watcher starting up")
    log.info("  Route   : %s → %s", config.ORIGIN, config.DESTINATION)
    log.info("  Train   : %s", config.TRAIN_NUMBER)
    log.info("  Date    : %s", config.TRAVEL_DATE)
    log.info("  Threshold: $%.2f", config.PRICE_THRESHOLD)
    log.info("  Interval: %ds ± %ds", config.POLL_INTERVAL_SECONDS, config.POLL_JITTER_SECONDS)
    log.info("  Headless: %s", config.HEADLESS)
    log.info("=" * 60)

    # Initialise database
    db.init_db()

    # Run one poll immediately so you don't wait 4 min for first result
    log.info("Running initial poll immediately …")
    poll_job()

    # Build scheduler with jitter applied each time the trigger fires
    scheduler = BackgroundScheduler()

    # APScheduler's IntervalTrigger doesn't natively support per-fire jitter,
    # so we use a small wrapper that reschedules itself with a fresh jitter
    # interval after each run.
    def _self_rescheduling_job():
        poll_job()
        # Remove old job and add new one with fresh jitter
        try:
            scheduler.remove_job("amtrak_poll")
        except Exception:
            pass
        next_secs = _jittered_seconds()
        log.info("Next poll in %d seconds (%.1f min).", next_secs, next_secs / 60)
        scheduler.add_job(
            _self_rescheduling_job,
            trigger=IntervalTrigger(seconds=next_secs),
            id="amtrak_poll",
            max_instances=1,
        )

    # Schedule the first recurring run
    first_interval = _jittered_seconds()
    log.info(
        "Scheduler started. First recurring poll in %d seconds.",
        first_interval,
    )
    scheduler.add_job(
        _self_rescheduling_job,
        trigger=IntervalTrigger(seconds=first_interval),
        id="amtrak_poll",
        max_instances=1,
    )
    scheduler.start()

    log.info("Press Ctrl+C to stop.\n")
    try:
        while True:
            time.sleep(1)
    except (KeyboardInterrupt, SystemExit):
        log.info("Shutdown requested — stopping scheduler …")
        scheduler.shutdown(wait=False)
        log.info("amtrak-watcher stopped.")


if __name__ == "__main__":
    main()
