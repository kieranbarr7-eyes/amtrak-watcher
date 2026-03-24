"""
db.py — SQLite helpers for amtrak-watcher.

Schema
------
price_history
  id          INTEGER  PRIMARY KEY AUTOINCREMENT
  train       TEXT     train number
  origin      TEXT     origin station code
  destination TEXT     destination station code
  travel_date TEXT     travel date (YYYY-MM-DD)
  price       REAL     coach fare in USD
  fetched_at  TEXT     ISO-8601 UTC timestamp of the reading
"""

import sqlite3
import logging
from datetime import datetime, timezone
from config import DB_PATH

log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Initialisation
# ---------------------------------------------------------------------------

def init_db() -> None:
    """Create the database and table if they don't already exist."""
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS price_history (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                train       TEXT    NOT NULL,
                origin      TEXT    NOT NULL,
                destination TEXT    NOT NULL,
                travel_date TEXT    NOT NULL,
                price       REAL    NOT NULL,
                fetched_at  TEXT    NOT NULL
            )
            """
        )
        conn.commit()
    log.debug("Database initialised at '%s'.", DB_PATH)


# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------

def insert_price(
    train: str,
    origin: str,
    destination: str,
    travel_date: str,
    price: float,
) -> None:
    """Insert one price reading with a UTC timestamp."""
    fetched_at = datetime.now(timezone.utc).isoformat()
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO price_history
                (train, origin, destination, travel_date, price, fetched_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (train, origin, destination, travel_date, price, fetched_at),
        )
        conn.commit()
    log.debug(
        "Stored price $%.2f for train %s (%s→%s) on %s.",
        price, train, origin, destination, travel_date,
    )


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------

def get_last_price(
    train: str,
    origin: str,
    destination: str,
    travel_date: str,
) -> float | None:
    """
    Return the most recent price reading for this route/train,
    or None if no previous reading exists.
    """
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT price FROM price_history
            WHERE train = ? AND origin = ? AND destination = ? AND travel_date = ?
            ORDER BY fetched_at DESC
            LIMIT 1
            """,
            (train, origin, destination, travel_date),
        ).fetchone()
    return float(row[0]) if row else None


def get_all_prices(
    train: str,
    origin: str,
    destination: str,
    travel_date: str,
) -> list[dict]:
    """
    Return all price readings for this route/train (oldest first).
    Each element is {'price': float, 'fetched_at': str}.
    """
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT price, fetched_at FROM price_history
            WHERE train = ? AND origin = ? AND destination = ? AND travel_date = ?
            ORDER BY fetched_at ASC
            """,
            (train, origin, destination, travel_date),
        ).fetchall()
    return [{"price": float(r[0]), "fetched_at": r[1]} for r in rows]


# ---------------------------------------------------------------------------
# Internal
# ---------------------------------------------------------------------------

def _connect() -> sqlite3.Connection:
    return sqlite3.connect(DB_PATH)
