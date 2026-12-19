"""Trend filter for the YRVI-MT 🚢 track: the website's frozen weekly snapshot.

The YRVI-MT rules (greer_project yrvi_mt*.py, run by yr-scheduler for the
website fund) decide each week on FRIDAY'S CLOSE and freeze that decision into a
snapshot served by /api/targets/csp?strategy=YRVI-MT:

  market.csp_gate          True when SPY is at or below its 50-day average → new
                           puts may open this week (only on names whose own close
                           is also at or below their 50-day average)
  market.qqq_parking_gate  True when SPY and QQQ are above their 50-day averages
                           and QQQ is above its 200-day → spare cash holds QQQ.
                           The two gates are mutually exclusive.
  rows                     eligible candidates, ranked by put bid / strike

Monday re-checks execution conditions only. It never recomputes the trend
decision from IBKR history, so a box and the website fund can't disagree about
which way the week went.

No valid snapshot means NO MT TRADES that week — no covered calls, no puts, no
QQQ change — exactly what the website fund does. That only happens when the
website's Friday capture failed, so the run says so loudly instead of falling
back to a different strategy.
"""
from datetime import date, datetime
from zoneinfo import ZoneInfo

import requests

from app_identity import request_headers
from config import RENDER_SECRET, RENDER_URL

NY = ZoneInfo("America/New_York")
STRATEGY = "YRVI-MT"


def active(settings: dict) -> bool:
    """The trend filter runs only on the wheel. CSP-only mode overrides it, the same
    way it overrides every other wheel rule."""
    return bool(settings.get("trend_filter_enabled")) and not settings.get("csp_only_mode")


def _today_ny() -> date:
    return datetime.now(NY).date()


def _unavailable(status: str, reasons: list, payload: dict | None = None) -> dict:
    p = payload or {}
    return {"ok": False, "status": status, "reasons": reasons,
            "observation_date": p.get("observation_date"), "entry_date": p.get("entry_date"),
            "expiry": p.get("expiry"), "csp_gate": None, "park_gate": None, "rows": [],
            "snapshot": None}


def validate(payload: dict, preview: bool, today: date | None = None) -> dict:
    """Check a snapshot payload is complete and belongs to the week being traded.

    preview=False (a live run): the snapshot's entry day must be TODAY — the website
    trades only on the entry day, and a mid-week Run Now must not act on a stale
    decision. preview=True (Run Screener / the weekend preview): the upcoming entry
    day, today or up to 3 days ahead, is accepted so the plan can be shown.
    """
    today = today or _today_ny()
    if not isinstance(payload, dict) or payload.get("strategy") != STRATEGY:
        return _unavailable("invalid_snapshot", ["not a YRVI-MT snapshot"])
    if payload.get("status") != "ready":
        return _unavailable(payload.get("status") or "not_ready",
                            payload.get("reasons") or ["snapshot not ready"], payload)
    market = payload.get("market") or {}
    csp, park = market.get("csp_gate"), market.get("qqq_parking_gate")
    rows = payload.get("rows")
    if type(csp) is not bool or type(park) is not bool or (csp and park):
        return _unavailable("invalid_snapshot", ["market gates missing or not exclusive"], payload)
    if not isinstance(rows, list) or payload.get("count") != len(rows):
        return _unavailable("invalid_snapshot", ["row count mismatch"], payload)
    try:
        entry = date.fromisoformat(payload["entry_date"])
    except (KeyError, TypeError, ValueError):
        return _unavailable("invalid_snapshot", ["missing entry date"], payload)
    if preview:
        if not 0 <= (entry - today).days <= 3:
            return _unavailable("stale_snapshot", [f"snapshot is for {entry}, not this week"], payload)
    elif entry != today:
        return _unavailable("not_entry_day",
                            [f"the MT week enters on {entry}; today is {today}"], payload)
    return {"ok": True, "status": "ready", "reasons": [],
            "observation_date": payload.get("observation_date"), "entry_date": str(entry),
            "expiry": payload.get("expiry"), "csp_gate": csp, "park_gate": park,
            "rows": rows, "snapshot": payload}


def fetch_snapshot(preview: bool = False) -> dict:
    """GET this week's frozen snapshot. Never raises: any failure is an unavailable
    snapshot, which the Monday run treats as a no-trade week."""
    try:
        r = requests.get(RENDER_URL, params={"secret": RENDER_SECRET, "strategy": STRATEGY},
                         headers=request_headers(), timeout=90)
        try:
            payload = r.json()
        except ValueError:
            return _unavailable(f"http_{r.status_code}", ["non-JSON response"])
        if r.status_code not in (200, 503):
            return _unavailable(f"http_{r.status_code}", [str(payload.get("error", ""))[:200]])
        return validate(payload, preview)
    except requests.RequestException as e:
        return _unavailable("request_failed", [type(e).__name__])


# A snapshot exists, but for another day: a mid-week Run Now must not act on it.
_NOT_CALLS_ONLY = {"not_entry_day"}


def calls_only(week: dict, preview: bool = False, today: date | None = None) -> bool:
    """No valid snapshot on the week's entry day → a calls-only week: the wheel's
    covered calls are still written, no new puts, the QQQ park untouched. The
    website's YRVI-MT fund runs the same rule from 12/21/2026 (greer_project #102):
    11/20–12/11/2026 froze no snapshot and it wrote no calls for four weeks. A live
    run qualifies only on the first trading day of the week (the entry day)."""
    if week.get("ok") or week.get("status") in _NOT_CALLS_ONLY:
        return False
    if preview:
        return True
    from market_calendar import is_first_trading_day_of_week
    return is_first_trading_day_of_week(today or _today_ny())


def calls_only_week(week: dict) -> dict:
    """The week the Monday run carries when calls_only(): both gates shut, flagged."""
    return {**week, "csp_gate": False, "park_gate": False, "calls_only": True}


def describe(mt: dict) -> str:
    """One line for logs and Discord."""
    if not mt.get("ok"):
        why = f"no valid MT snapshot ({mt.get('status')}: {', '.join(mt.get('reasons') or [])})"
        return why + (" — covered calls only, no new puts, QQQ unchanged" if mt.get("calls_only") else "")
    gate = ("puts OPEN (SPY at/below its 50-day)" if mt["csp_gate"]
            else "QQQ park ON (uptrend)" if mt["park_gate"] else "both gates closed — cash")
    return (f"week of {mt['entry_date']} (Friday {mt['observation_date']} close): {gate}, "
            f"{len(mt['rows'])} ranked candidate(s), expiry {mt['expiry']}")


def targets(week: dict, excluded: set | None = None) -> list:
    """The snapshot's eligible candidates as screener-format targets, in the website's
    rank order (put bid / strike, highest first). The trader still re-quotes each on
    IBKR at execution and applies the app's execution checks (Min Bid Yield, Trader
    Max Delta, spread, open interest)."""
    excluded = {t.upper() for t in (excluded or set())}
    out = []
    for rank, r in enumerate(week.get("rows") or [], 1):
        try:
            ticker = str(r["ticker"]).upper()
            if r.get("eligible") is False or ticker in excluded:
                continue
            strike, bid = float(r["put_20d_strike"]), float(r["put_20d_bid"])
            price = float(r.get("underlying_price") or 0)
            expiry = date.fromisoformat(str(r["expiry"])[:10])
            if strike <= 0 or bid <= 0 or price <= 0:
                continue
        except (KeyError, TypeError, ValueError):
            continue
        out.append({
            "ticker":              ticker,
            "put_20d_strike":      strike,
            "put_20d_premium":     bid,
            "put_20d_premium_pct": bid / strike,
            "put_20d_delta":       float(r.get("put_20d_delta") or -0.20),
            "iv_atm":              float(r.get("iv_atm") or 0),
            "latest_price":        price,
            "underlying_price":    price,
            "_buffer_pct":         (price - strike) / price,
            "expiry":              expiry.strftime("%a, %d %b %Y 00:00:00 GMT"),
            "days_to_earnings":    r.get("days_to_earnings_at_entry"),
            "earnings_date":       r.get("earnings_date"),
            "sector":              r.get("sector") or "",
            "wheel_fit":           "Wheel-ready",
            "_score":              bid / strike,
            "mt_rank":             rank,
        })
    return out


SLOT_NAV = 50_000          # one put slot per $50k of net liq, never fewer than 2
TICKER_CAP = 100_000       # max put notional (strike x 100 x contracts) per ticker


def slots(net_liq: float | None) -> int:
    """The website fund's position count: max(2, floor(NAV / $50k))."""
    try:
        return max(2, int(float(net_liq) // SLOT_NAV))
    except (TypeError, ValueError):
        return 2


def size(targets: list, budget: float, n: int) -> list:
    """The website fund's allocation for the first n ranked picks: one contract to
    each affordable pick in rank order, then one more at a time to whichever pick
    has the least money in it, until the budget or the $100k-per-ticker cap stops
    it. Returns position_sizer-format CSP positions."""
    picks, left = [], float(budget or 0)
    for t in targets:
        if len(picks) >= n:
            break
        unit = t["put_20d_strike"] * 100
        if unit <= left and unit <= TICKER_CAP:
            picks.append([t, 1])
            left -= unit
    while True:
        room = [p for p in picks
                if p[0]["put_20d_strike"] * 100 <= left
                and p[0]["put_20d_strike"] * 100 * (p[1] + 1) <= TICKER_CAP]
        if not room:
            break
        p = min(room, key=lambda p: (p[0]["put_20d_strike"] * 100 * p[1], picks.index(p)))
        p[1] += 1
        left -= p[0]["put_20d_strike"] * 100
    out = []
    for t, k in picks:
        out.append({
            "ticker":           t["ticker"],
            "action_type":      "CSP",
            "strike":           t["put_20d_strike"],
            "premium":          t["put_20d_premium"],
            "expiry":           t["expiry"],
            "contracts":        k,
            "capital_used":     t["put_20d_strike"] * 100 * k,
            "premium_total":    round(k * t["put_20d_premium"] * 100, 2),
            "yield_pct":        t["put_20d_premium_pct"] * 100,
            "delta":            t["put_20d_delta"],
            "iv_atm":           t["iv_atm"],
            "sector":           t.get("sector", ""),
            "latest_price":     t["latest_price"],
            "buffer_pct":       t["_buffer_pct"] * 100,
            "buyzone":          False,
            "days_to_earnings": t.get("days_to_earnings"),
            "mt_rank":          t.get("mt_rank"),
        })
    return out


def peek() -> dict:
    """The latest snapshot for DISPLAY (Settings / This Week): its gates and dates
    even when it's for another week, plus whether a live run could trade on it."""
    week = fetch_snapshot(preview=True)
    if week["ok"]:
        return {**week, "tradeable": week["entry_date"] == str(_today_ny())}
    return {**week, "tradeable": False}
