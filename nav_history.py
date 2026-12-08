"""Account-value (Net Liq) history, for the Dashboard's Yahoo-style period chart.

IBKR's API has no "what was my account worth on <date>" call, so the app keeps
its own record from the Net Liq it already reads every poll:

  daily     one value per trading day (ET), last reading of the day wins, so a
            day closes on its final reading — like a stock's daily close
  intraday  one point per 5 minutes during regular hours, kept for 7 days,
            for the 1D and 5D views

History is keyed by IBKR ACCOUNT ID, never by paper/live mode alone: a paper
account's values must never be drawn on the live account's chart (and the
dashboard asks for the account it is currently connected to).

Past daily values are never rewritten — a day is only written while it is the
current day. The file is a display cache, not trading state: losing it loses
the chart's history, nothing else.
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timedelta, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

from market_calendar import is_trading_day

ET = ZoneInfo("America/New_York")
_CONTAINERIZED = os.environ.get("YRVI_CONTAINERIZED", "0") == "1"
NAV_FILE = (
    Path("/data/nav_history.json") if _CONTAINERIZED
    else Path(__file__).parent / "nav_history.json"
)

INTRADAY_STEP_SEC  = 5 * 60
INTRADAY_KEEP_DAYS = 7
# Persist at most this often; a reading in between only updates memory. Every
# intraday point lands on its own write anyway (one per INTRADAY_STEP_SEC).
_WRITE_EVERY_SEC   = 5 * 60

_OPEN  = dtime(9, 30)
_CLOSE = dtime(16, 0)

_lock = threading.Lock()
_data: dict | None = None
_last_write = 0.0


def _load() -> dict:
    global _data
    if _data is None:
        try:
            _data = json.loads(NAV_FILE.read_text()) if NAV_FILE.exists() else {}
        except Exception:
            _data = {}
        _data.setdefault("accounts", {})
    return _data


def _save() -> None:
    global _last_write
    tmp = NAV_FILE.with_name(NAV_FILE.name + ".tmp")
    tmp.write_text(json.dumps(_data, separators=(",", ":")))
    tmp.replace(NAV_FILE)
    _last_write = time.time()


def market_open_now(now: datetime | None = None) -> bool:
    now = (now or datetime.now(ET)).astimezone(ET)
    return is_trading_day(now.date()) and _OPEN <= now.time() <= _CLOSE


def record(account: str, net_liq, now: datetime | None = None) -> None:
    """Record one Net Liq reading. Silently ignores unusable values — a blank
    or zero read (gateway mid-reconnect) must never become a chart point."""
    try:
        value = float(net_liq)
    except (TypeError, ValueError):
        return
    if not account or value <= 0:
        return
    now = (now or datetime.now(ET)).astimezone(ET)
    today = now.date()
    if not is_trading_day(today):
        return  # weekends/holidays would only repeat Friday's close
    # Before the open the account still shows the prior close; don't let a
    # 7 AM read stand in for today's close if the box goes down before 9:30.
    if now.time() < _OPEN:
        return

    with _lock:
        d = _load()
        acct = d["accounts"].setdefault(account, {"daily": {}, "intraday": []})
        changed = False

        key = today.isoformat()
        if acct["daily"].get(key) != round(value, 2):
            acct["daily"][key] = round(value, 2)
            changed = True

        if now.time() <= _CLOSE:
            pts = acct["intraday"]
            ts = int(now.timestamp())
            if not pts or ts - pts[-1][0] >= INTRADAY_STEP_SEC:
                pts.append([ts, round(value, 2)])
                cutoff = ts - INTRADAY_KEEP_DAYS * 86400
                acct["intraday"] = [p for p in pts if p[0] >= cutoff]
                changed = True
                force = True
            else:
                force = False
        else:
            force = False

        if changed and (force or time.time() - _last_write >= _WRITE_EVERY_SEC):
            try:
                _save()
            except Exception as e:
                print(f"[nav_history] save failed: {e}")


def flush() -> None:
    with _lock:
        if _data is not None:
            try:
                _save()
            except Exception as e:
                print(f"[nav_history] save failed: {e}")


def history(account: str) -> dict:
    """{"daily": [[YYYY-MM-DD, value], ...] oldest first, "intraday": [[epoch_s, value], ...]}"""
    with _lock:
        acct = _load()["accounts"].get(account) or {"daily": {}, "intraday": []}
        return {
            "daily":    sorted(acct["daily"].items()),
            "intraday": list(acct["intraday"]),
        }
