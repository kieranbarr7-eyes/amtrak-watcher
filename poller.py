"""
poller.py — Playwright-based Amtrak price scraper for amtrak-watcher.

Flow
----
1. Launch a Chromium browser (headless controlled by config.HEADLESS).
2. Navigate directly to Amtrak's pre-filled results URL — bypassing the Angular
   booking form entirely.
   URL format:
     https://www.amtrak.com/tickets/departure.html
       #df=MM/DD/YYYY&dt=&ot=One-Way&org=ORIGIN&dst=DEST&fs=&ad=1&cx=0...
3. Register a page.on("response") listener BEFORE page.goto() so every API
   call triggered during page load is captured — including the fare query.
4. Wait for networkidle + an extra 8 s settle window for secondary API calls.
5. Parse JSON from captured fare-keyword responses (Strategy 0).
6. Fall back to JS DOM walk, regex scan, and page-minimum if needed.

Why direct URL instead of form filling?
----------------------------------------
Adobe Analytics telemetry after form submission confirmed:
  v45=no-departure-station  v46=no-arrival-station
The Angular form model never received station values despite the DOM showing
ng-valid.  Navigating directly to the results URL bypasses this problem
entirely — Amtrak's SSR/Angular router reads the hash parameters and fires
the fare query on its own.

Debug tip
---------
Set  HEADLESS = False  in config.py  to watch the browser live.
"""

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

import requests as _requests
from playwright.sync_api import (
    Browser,
    Page,
    Playwright,
    Request,
    Response,
    sync_playwright,
    TimeoutError as PWTimeoutError,
)
from playwright_stealth import Stealth

import config

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Station code → full name  (kept for logging / alert messages)
# ---------------------------------------------------------------------------
STATION_NAMES: dict[str, str] = {
    "NYP": "New York Penn Station",
    "PHL": "Philadelphia",
    "WAS": "Washington Union Station",
    "BOS": "Boston South Station",
    "PVD": "Providence",
    "NHV": "New Haven",
    "STM": "Stamford",
    "WIL": "Wilmington",
    "BAL": "Baltimore",
    "NWK": "Newark",
    "BBY": "Baltimore Penn",
    "ABE": "Allentown",
    "ALB": "Albany-Rensselaer",
    "BUF": "Buffalo-Depew",
    "CHI": "Chicago Union Station",
    "CLV": "Cleveland",
    "PGH": "Pittsburgh",
    "RTE": "Route 128",
    "SPG": "Springfield",
    "TRE": "Trenton",
    "MET": "Metropark",
    "EWR": "Newark Airport",
}

# URL keywords that indicate an Amtrak fare/results API endpoint.
# Any 200-OK JSON response whose URL contains one of these is a candidate.
_FARE_URL_KEYWORDS = [
    "journey", "trip", "fare", "result", "train", "search",
    "schedule", "offer", "availab", "departure", "graphql",
    "/api/", "services",
]

# ---------------------------------------------------------------------------
# Public entry-point
# ---------------------------------------------------------------------------

def fetch_price() -> float:
    """
    Launch browser, scrape the coach fare, return it as a float.
    Raises RuntimeError if the price cannot be found.

    Stealth mode
    ------------
    Stealth().use_sync() wraps sync_playwright() so that every browser and
    every page created inside the context automatically has all bot-detection
    evasions applied (navigator.webdriver=false, chrome runtime shims,
    canvas noise, etc.) before any script runs on the page.
    """
    stealth = Stealth(
        # Enable chrome.runtime shim — some WAFs check window.chrome.runtime
        chrome_runtime=True,
        # Keep navigator.webdriver patched (default True)
        navigator_webdriver=True,
        # Use our desktop UA so navigator.userAgent matches
        navigator_user_agent_override=_DESKTOP_UA,
        navigator_platform_override="Win32",
        navigator_vendor_override="Google Inc.",
    )
    with stealth.use_sync(sync_playwright()) as pw:
        browser = _launch(pw)
        try:
            page = browser.new_page()
            _configure_page(page)
            # Belt-and-suspenders: apply stealth directly to the page as well
            # so init scripts are injected even if use_sync() hooking missed
            # this particular new_page() call.
            stealth.apply_stealth_sync(page)
            log.info("Stealth evasions applied to page.")
            return _scrape(page)
        finally:
            browser.close()


# ---------------------------------------------------------------------------
# Browser / page setup
# ---------------------------------------------------------------------------

def _launch(pw: Playwright) -> Browser:
    return pw.chromium.launch(
        headless=config.HEADLESS,
        args=[
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
        ],
    )


_DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/125.0.0.0 Safari/537.36"
)


def _configure_page(page: Page) -> None:
    """Full-HD desktop viewport + matching UA string."""
    page.set_viewport_size({"width": 1920, "height": 1080})
    page.set_extra_http_headers(
        {
            "User-Agent": _DESKTOP_UA,
            "Accept-Language": "en-US,en;q=0.9",
        }
    )


# ---------------------------------------------------------------------------
# Main scrape orchestration
# ---------------------------------------------------------------------------

def _scrape(page: Page) -> float:
    try:
        fare_responses = _navigate_to_results(page)
        _wait_for_results(page)
        price = _extract_price(page, fare_responses=fare_responses)
        log.info(
            "Train %s  %s→%s  %s  →  $%.2f",
            config.TRAIN_NUMBER,
            config.ORIGIN,
            config.DESTINATION,
            config.TRAVEL_DATE,
            price,
        )
        return price
    except Exception as exc:
        _save_debug_artifacts(page, label="scrape_error")
        raise RuntimeError(f"Scrape failed: {exc}") from exc


# ---------------------------------------------------------------------------
# Step 1 — Navigate directly to the pre-filled results URL
# ---------------------------------------------------------------------------

def _navigate_to_results(page: Page) -> list[dict]:
    """
    Build Amtrak's results URL from config values and navigate directly to it.

    The response listener is registered BEFORE page.goto() so that every API
    call that fires during Angular bootstrap — including the initial fare query
    — is captured.  We then give the page an extra 8 s after networkidle to
    collect any secondary calls.

    Returns a list of dicts: [{"url": str, "json": object}, ...]
    """
    # Convert TRAVEL_DATE (YYYY-MM-DD) → MM/DD/YYYY for the URL hash
    y, m, d = config.TRAVEL_DATE.split("-")
    date_param = f"{m}/{d}/{y}"

    url = (
        "https://www.amtrak.com/tickets/departure.html"
        f"#df={date_param}&dt=&ot=One-Way"
        f"&org={config.ORIGIN}&dst={config.DESTINATION}"
        "&fs=&ad=1&cx=0&sc=0&se=0&ck=0&vc=0"
    )
    log.info(
        "Navigating directly to Amtrak results URL:\n  %s", url
    )

    # _FARE_ENDPOINT is the confirmed Amtrak fare API URL (found from prior run).
    # We intercept both the outgoing request (to capture headers + POST body)
    # and the incoming response (to parse JSON fare data).
    _FARE_ENDPOINT = "journey-solution-option"

    captured: list[Response] = []

    # Store the most recent outgoing request to the fare endpoint so we can
    # replay it directly with requests.Session after the browser run.
    fare_request_snapshot: dict | None = None  # {"url", "method", "headers", "body"}

    def _on_request(req: Request) -> None:
        if _FARE_ENDPOINT in req.url:
            try:
                body = req.post_data
            except Exception:
                body = None
            fare_request_snapshot_holder["data"] = {
                "url":     req.url,
                "method":  req.method,
                "headers": dict(req.headers),
                "body":    body,
            }
            log.info(
                "Outgoing fare request intercepted:\n"
                "  method  : %s\n"
                "  url     : %s\n"
                "  headers : %s\n"
                "  body    : %s",
                req.method,
                req.url,
                json.dumps(dict(req.headers), indent=4),
                body,
            )

    def _on_response(r: Response) -> None:
        log.info("Network response: %s  status=%d", r.url, r.status)
        captured.append(r)

    # Use a mutable container so the nested closure can write back to us.
    fare_request_snapshot_holder: dict = {"data": None}

    # Register BEFORE goto — captures everything including fare query on load.
    page.on("request",  _on_request)
    page.on("response", _on_response)

    try:
        page.goto(
            url,
            wait_until="networkidle",
            timeout=config.PAGE_LOAD_TIMEOUT_MS,
        )
    except PWTimeoutError:
        log.warning(
            "page.goto() timed out waiting for networkidle — continuing anyway "
            "with %d responses already captured.",
            len(captured),
        )
    log.info("Navigation complete — current URL: %s", page.url)

    # Dismiss OneTrust cookie banner if it appears (blocks no clicks here, but
    # some secondary API calls might only fire after it's dismissed).
    try:
        btn = page.locator("#onetrust-accept-btn-handler")
        btn.wait_for(state="visible", timeout=6_000)
        btn.click()
        log.info("Dismissed OneTrust cookie banner.")
        page.wait_for_timeout(500)
    except PWTimeoutError:
        log.debug("OneTrust banner not found or already dismissed.")
    except Exception as _e:
        log.debug("Cookie banner dismissal failed: %s", _e)

    # Extra settle window — Angular may fire a secondary fare query after
    # the cookie banner is dismissed and the router finishes bootstrapping.
    log.info(
        "Waiting 8 s for secondary API calls … (%d responses so far)",
        len(captured),
    )
    page.wait_for_timeout(8_000)

    page.remove_listener("request",  _on_request)
    page.remove_listener("response", _on_response)
    log.info(
        "Response collection done — %d total responses captured", len(captured)
    )

    # ── Direct requests probe ─────────────────────────────────────────────────
    # Whether or not the browser got a 200, try replaying the fare request
    # directly via requests.Session using the browser's cookies.  This reveals
    # whether the endpoint is reachable outside the browser (useful if we want
    # to poll without a full browser launch later).
    fare_req = fare_request_snapshot_holder["data"]
    if fare_req:
        _try_direct_request(page, fare_req)
    else:
        log.info(
            "No fare endpoint request intercepted in browser — "
            "skipping direct requests probe."
        )

    # ── Parse JSON from fare-keyword URL responses ────────────────────────────
    fare_candidates: list[dict] = []
    keyword_hits = 0
    for r in captured:
        url_lower = r.url.lower()
        if not any(k in url_lower for k in _FARE_URL_KEYWORDS):
            continue
        keyword_hits += 1
        if r.status != 200:
            log.info(
                "Skipping non-200 response at keyword URL: %s (%d)", r.url, r.status
            )
            continue
        try:
            data = r.json()
            top_keys = (
                list(data.keys())
                if isinstance(data, dict)
                else (
                    f"[{type(data).__name__}, "
                    f"len={len(data) if hasattr(data, '__len__') else '?'}]"
                )
            )
            log.info(
                "JSON response from %s — top-level keys: %s", r.url, top_keys
            )
            fare_candidates.append({"url": r.url, "json": data})
        except Exception as exc:
            log.info("Non-JSON response at keyword URL %s: %s", r.url, exc)

    log.info(
        "Fare-keyword JSON responses found: %d  (of %d keyword-URL responses, "
        "%d total)",
        len(fare_candidates),
        keyword_hits,
        len(captured),
    )
    return fare_candidates


# ---------------------------------------------------------------------------
# Direct requests probe — replay fare API call outside the browser
# ---------------------------------------------------------------------------

def _try_direct_request(page: Page, fare_req: dict) -> None:
    """
    Attempt to replay the fare API call directly with requests.Session using
    the cookies from the live browser context.

    This tells us whether the endpoint is accessible without a full browser
    (useful for switching to a lightweight polling loop later).  The result
    is logged but never used for price extraction — it's purely diagnostic.

    Parameters
    ----------
    page     : the live Playwright Page (used to extract cookies)
    fare_req : {"url", "method", "headers", "body"} captured from the browser
    """
    target_url = fare_req["url"]
    method     = fare_req["method"].upper()
    body_raw   = fare_req.get("body")       # str | None

    log.info(
        "Direct requests probe — replaying %s %s outside the browser …",
        method, target_url,
    )

    # ── Extract cookies from the browser context ──────────────────────────────
    try:
        browser_cookies = page.context.cookies()   # list[dict]
        cookie_jar: dict[str, str] = {
            c["name"]: c["value"] for c in browser_cookies
        }
        log.info(
            "Browser cookies extracted (%d total): %s",
            len(cookie_jar),
            list(cookie_jar.keys()),
        )
    except Exception as exc:
        log.warning("Could not extract browser cookies: %s", exc)
        cookie_jar = {}

    # ── Build headers ─────────────────────────────────────────────────────────
    # Start from the headers the browser actually sent, then override a few
    # pseudo-headers (which requests can't send) and add missing ones.
    browser_hdrs: dict[str, str] = fare_req.get("headers", {})
    headers = {
        k: v for k, v in browser_hdrs.items()
        if not k.startswith(":")          # drop HTTP/2 pseudo-headers
    }
    # Ensure a sensible User-Agent and Origin/Referer are present
    headers.setdefault("User-Agent",  _DESKTOP_UA)
    headers.setdefault("Origin",      "https://www.amtrak.com")
    headers.setdefault("Referer",     "https://www.amtrak.com/")
    headers.setdefault("Accept",      "application/json, text/plain, */*")
    headers.setdefault("Accept-Language", "en-US,en;q=0.9")

    log.info(
        "Request headers for direct probe:\n%s",
        json.dumps(headers, indent=4),
    )

    # ── Fire the request ──────────────────────────────────────────────────────
    session = _requests.Session()
    session.cookies.update(cookie_jar)

    try:
        if method == "POST":
            # Try to parse body as JSON first; fall back to raw string.
            try:
                payload = json.loads(body_raw) if body_raw else None
                resp = session.post(
                    target_url,
                    json=payload,
                    headers=headers,
                    timeout=20,
                    allow_redirects=True,
                )
            except (json.JSONDecodeError, TypeError):
                resp = session.post(
                    target_url,
                    data=body_raw,
                    headers=headers,
                    timeout=20,
                    allow_redirects=True,
                )
        else:
            resp = session.get(
                target_url,
                headers=headers,
                timeout=20,
                allow_redirects=True,
            )

        log.info(
            "Direct probe response: HTTP %d  content-type=%s  length=%d bytes",
            resp.status_code,
            resp.headers.get("content-type", "unknown"),
            len(resp.content),
        )

        # Log response body — try JSON pretty-print, fall back to raw text.
        try:
            body_json = resp.json()
            log.info(
                "Direct probe response body (JSON):\n%s",
                json.dumps(body_json, indent=2)[:4_000],   # cap at 4 kB in logs
            )
        except Exception:
            text = resp.text[:2_000]
            log.info("Direct probe response body (raw text):\n%s", text)

    except Exception as exc:
        log.warning("Direct requests probe failed with exception: %s", exc)


# ---------------------------------------------------------------------------
# Step 2 — Post-navigate settle and DOM snapshot
# ---------------------------------------------------------------------------

def _wait_for_results(page: Page) -> None:
    """
    Save a results_page debug artifact for inspection if price extraction fails.

    The 8-second settle window in _navigate_to_results already waited for the
    API calls.  This function just snapshots the rendered DOM.
    """
    log.info("Post-navigate settle — current URL: %s", page.url)
    page.wait_for_timeout(2_000)
    _save_debug_artifacts(page, label="results_page")
    log.info("Saved results_page artifact — check debug_screenshots/")


# ---------------------------------------------------------------------------
# Step 3 — Extract the Coach fare for our train number
# ---------------------------------------------------------------------------

def _extract_price(page: Page, fare_responses: list[dict] | None = None) -> float:
    """
    Four-strategy price extraction:
    0. API JSON     — parse the captured network response JSON directly
                      (fastest and most reliable when the endpoint is known).
    1. JS DOM walk  — find a leaf element with the train number, climb up to
                      a container that mentions "coach", return its price.
    2. Regex scan   — scan HTML for a price within ±1000 chars of both the
                      train number and "coach".
    3. Page minimum — smallest sensible dollar amount on the page (warns).
    """
    train_num = config.TRAIN_NUMBER

    # ── Strategy 0: API JSON ──────────────────────────────────────────────────
    if fare_responses:
        log.info(
            "Strategy 0: parsing %d captured API JSON response(s) for train %s …",
            len(fare_responses), train_num,
        )
        for candidate in fare_responses:
            price = _parse_fare_from_json(
                candidate["json"], train_num, candidate["url"]
            )
            if price is not None:
                log.info(
                    "Strategy 0 (API JSON) found price $%.2f from %s",
                    price, candidate["url"],
                )
                return price
        log.info("Strategy 0: no fare found in any captured API JSON response")
    else:
        log.info("Strategy 0: no API responses captured — skipping")

    # ── HTML-based fallbacks ──────────────────────────────────────────────────
    html = page.content()
    log.info(
        "HTML fallback — page URL: %s  HTML length: %d chars",
        page.url, len(html),
    )
    train_mentions = html.count(train_num)
    dollar_mentions = html.count("$")
    coach_mentions  = html.lower().count("coach")
    log.info(
        "Page content indicators — train_num %r: %d | '$': %d | 'coach': %d",
        train_num, train_mentions, dollar_mentions, coach_mentions,
    )

    # ── Strategy 1: JavaScript DOM walk ──────────────────────────────────────
    log.info("Strategy 1: JS DOM walk for train %r near 'coach' label …", train_num)
    price = page.evaluate(
        """
        (trainNum) => {
            const parsePrice = (text) => {
                const m = text.match(/\\$\\s*([\\d,]+(?:\\.\\d{1,2})?)/);
                return m ? parseFloat(m[1].replace(/,/g, '')) : null;
            };
            const trainRe = new RegExp('(?:^|\\\\D)' + trainNum + '(?:\\\\D|$)');
            for (const el of document.querySelectorAll('*')) {
                if (el.children.length > 10) continue;
                const txt = (el.textContent || '').trim();
                if (!trainRe.test(txt)) continue;
                let node = el;
                for (let i = 0; i < 10; i++) {
                    const ctxt = node.textContent || '';
                    const p = parsePrice(ctxt);
                    if (p !== null && p > 1 && p < 10000 && /coach/i.test(ctxt))
                        return p;
                    if (!node.parentElement) break;
                    node = node.parentElement;
                }
            }
            return null;
        }
        """,
        train_num,
    )
    if price is not None:
        log.info("Strategy 1 (DOM walk) found price: $%.2f", price)
        return float(price)
    log.info("Strategy 1 result: FAIL — no train+coach price node found in DOM")

    # ── Strategy 2: Regex scan ────────────────────────────────────────────────
    log.info("Strategy 2: regex scan of raw HTML for train %r near 'coach' …", train_num)
    price = _regex_price_scan(html, train_num)
    if price is not None:
        log.info("Strategy 2 (regex) found price: $%.2f", price)
        return float(price)
    log.info(
        "Strategy 2 result: FAIL — no price within 1000 chars of train number + 'coach'"
    )

    # ── Strategy 3: Page minimum ──────────────────────────────────────────────
    log.info("Strategy 3: page-minimum fallback — scanning all $N.NN amounts …")
    all_prices = re.findall(r'\$\s*([\d,]+(?:\.\d{1,2})?)', html)
    numeric = [
        float(p.replace(",", ""))
        for p in all_prices
        if 1 < float(p.replace(",", "")) < 10_000
    ]
    log.info(
        "Strategy 3: found %d sensible dollar amounts on page: %s",
        len(numeric), sorted(numeric)[:10],
    )
    if numeric:
        min_price = min(numeric)
        log.warning(
            "Train %s not uniquely matched. Using page minimum $%.2f. "
            "Check debug_screenshots/ for the results HTML.",
            train_num, min_price,
        )
        return min_price

    log.info("Strategy 3 result: FAIL — no dollar amounts at all on page")
    _save_debug_artifacts(page, label="no_price_found")
    raise RuntimeError(
        f"Could not find coach fare for train {train_num}. "
        f"Debug artifacts saved to '{config.DEBUG_SCREENSHOT_DIR}/'."
    )


# ---------------------------------------------------------------------------
# API JSON fare parser
# ---------------------------------------------------------------------------

def _parse_fare_from_json(data: object, train_num: str, url: str) -> float | None:
    """
    Walk the JSON payload from an Amtrak API response and return the lowest
    Coach-class fare for the configured train number.

    We don't know the exact schema until we see a real response, so this uses
    a recursive search that:
      1. Converts every sub-object to its string representation and checks
         whether the train number appears anywhere inside it.
      2. Within matching sub-objects, looks for price/fare/amount fields whose
         keys contain common fare-related words, combined with a class-name
         field that contains "coach".
      3. Returns the lowest matching dollar amount found.

    The first run's logs will show the top-level keys of every captured
    response — use those to write a more targeted parser once the schema
    is known.
    """
    if data is None:
        return None

    if isinstance(data, list):
        log.info(
            "_parse_fare_from_json: top level is list[%d] from %s", len(data), url
        )
        results = [_parse_fare_from_json(item, train_num, url) for item in data]
        prices  = [p for p in results if p is not None]
        return min(prices) if prices else None

    if not isinstance(data, dict):
        return None

    log.info(
        "_parse_fare_from_json: top-level keys from %s → %s", url, list(data.keys())
    )
    return _search_json_for_fare(data, train_num, depth=0)


def _search_json_for_fare(
    obj: object,
    train_num: str,
    depth: int,
    _max_depth: int = 12,
) -> float | None:
    """
    Recursively search a JSON object for a Coach fare matching train_num.

    Strategy:
    • At every dict, check whether train_num appears somewhere in the dict's
      string representation (fast pre-filter before descending).
    • Within matching dicts, look for keys that suggest a fare amount
      (price, fare, amount, cost, lowestFare, coach, value …) and coerce
      their values to float.  Accept amounts between $1 and $9,999.
    • Log any candidate amounts found at each matching dict.
    """
    if depth > _max_depth or obj is None:
        return None

    if isinstance(obj, list):
        prices = [_search_json_for_fare(item, train_num, depth + 1) for item in obj]
        valid  = [p for p in prices if p is not None]
        return min(valid) if valid else None

    if not isinstance(obj, dict):
        return None

    # Fast pre-filter: if train_num doesn't appear anywhere in this subtree, skip.
    obj_text = str(obj)
    if train_num not in obj_text:
        return None

    _PRICE_KEYS = {
        "price", "fare", "amount", "cost", "lowestfare", "lowestprice",
        "value", "totalfare", "coachfare", "ticketprice", "startingprice",
        "baseprice", "rate",
    }
    _CLASS_KEYS = {
        "class", "category", "cabin", "service", "type", "travelclass",
        "accommodationtype", "level",
    }

    candidate_prices: list[float] = []
    class_values: list[str] = []

    for k, v in obj.items():
        k_lower = k.lower()
        # Collect class-label values (to filter for "coach" later)
        if any(ck in k_lower for ck in _CLASS_KEYS) and isinstance(v, str):
            class_values.append(v.lower())
        # Collect price-like numeric values
        if any(pk in k_lower for pk in _PRICE_KEYS):
            try:
                amt = float(str(v).replace(",", "").replace("$", "").strip())
                if 1 < amt < 9_999:
                    candidate_prices.append(amt)
            except (ValueError, TypeError):
                pass

    if candidate_prices:
        has_coach_hint = any("coach" in cv for cv in class_values)
        log.info(
            "depth=%d  train=%s  candidate_prices=%s  class_values=%s  "
            "has_coach_hint=%s",
            depth, train_num, candidate_prices, class_values[:5], has_coach_hint,
        )
        if has_coach_hint or not class_values:
            # No explicit class label OR explicitly labelled Coach → take minimum
            return min(candidate_prices)

    # Recurse into child values
    child_prices = [
        _search_json_for_fare(v, train_num, depth + 1)
        for v in obj.values()
    ]
    valid = [p for p in child_prices if p is not None]
    return min(valid) if valid else None


# ---------------------------------------------------------------------------
# Utility helpers
# ---------------------------------------------------------------------------

def _regex_price_scan(html: str, train_num: str) -> float | None:
    """
    Return the lowest price within 1 000 chars of both the train number and
    the word "coach" in the raw page HTML.  Returns None if nothing matches.
    """
    train_positions = [
        m.start()
        for m in re.finditer(
            r"(?:^|\D)" + re.escape(train_num) + r"(?:\D|$)", html
        )
    ]
    if not train_positions:
        return None

    price_re = re.compile(r"\$\s*([\d,]+(?:\.\d{1,2})?)")
    best: float | None = None

    for tp in train_positions:
        window = html[max(0, tp - 200) : tp + 1_000]
        if not re.search(r"coach", window, re.IGNORECASE):
            continue
        for m in price_re.finditer(window):
            val = float(m.group(1).replace(",", ""))
            if 1 < val < 10_000:
                if best is None or val < best:
                    best = val

    return best


def _save_debug_artifacts(page: Page, label: str = "debug") -> None:
    """
    Save a timestamped full-page screenshot and raw HTML dump to
    DEBUG_SCREENSHOT_DIR for post-mortem selector debugging.

    The screenshot is attempted independently of the HTML dump so that a
    renderer hang (or a very tall page timing out) never prevents the HTML
    from being written — and vice-versa.
    """
    try:
        debug_dir = Path(config.DEBUG_SCREENSHOT_DIR)
        debug_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        shot = debug_dir / f"{ts}_{label}.png"
        dump = debug_dir / f"{ts}_{label}.html"

        # Screenshot — 10 s timeout; failure is non-fatal.
        try:
            page.screenshot(path=str(shot), full_page=True, timeout=10_000)
            log.warning("Screenshot saved → %s", shot)
        except Exception as shot_ex:
            log.warning(
                "Screenshot skipped (%s) — continuing with HTML dump.", shot_ex
            )

        # HTML dump — always attempted regardless of screenshot outcome.
        try:
            dump.write_text(page.content(), encoding="utf-8")
            log.warning("HTML dump saved → %s", dump)
        except Exception as dump_ex:
            log.error("HTML dump failed: %s", dump_ex)

    except Exception as ex:
        log.error("Could not save debug artifacts: %s", ex)
