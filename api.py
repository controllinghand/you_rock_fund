"""YRVI Management Dashboard — FastAPI backend."""
import asyncio
import json
import logging
import os
import re
import socket
import subprocess
import threading
import time
import traceback

logger = logging.getLogger(__name__)
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    import nest_asyncio
    nest_asyncio.apply()
except (ValueError, ImportError):
    # uvloop doesn't support nest_asyncio; the per-thread loop setup below handles ib_insync instead
    pass

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

import log_setup
from secrets_client import get_secret
from app_identity import request_headers
from market_calendar import is_market_holiday, is_first_trading_day_of_week
from tracks import all_tracks, resolve_track
import nav_history

# The api is an entry point and had never configured the root logger, so the
# first lazily-imported module (wheel_manager, on a dashboard Run Now) captured
# it — which is how this container's ib_insync chatter ended up in wheel_log.txt.
log_setup.configure_root("api_log.txt")

load_dotenv()

def _read_secret_or_env(secret_name: str, env_name: str) -> str:
    return get_secret(secret_name, env_name)

BASE_DIR = Path(__file__).parent
STATE_FILE = BASE_DIR / "state.json"
YTD_FILE = BASE_DIR / "ytd_tracker.json"
SETTINGS_FILE = BASE_DIR / "settings.json"
SETTINGS_DEFAULT_FILE = BASE_DIR / "settings_default.json"
IBC_CONFIG_FILE = BASE_DIR / "ibc_config.ini"
TRADE_LOG_FILE = BASE_DIR / "trade_log.json"

LIVE_REQUIRED_SECRETS = {
    "account_live":      "your_live_account_number (starts with U)",
    "tws_userid_live":   "your_live_ibkr_username",
    "tws_password_live": "your_live_ibkr_password",
}

# Operator-local time, from Dashboard → Settings → Timezone (see app_timezone).
# Aliased to the historical name so the existing datetime.now(PST) call sites
# read unchanged; it is no longer necessarily Pacific.
from app_timezone import LOCAL_TZ as PST  # noqa: E402

# Eastern is NOT operator-configurable: IBKR invalidates the weekly IB Key token
# at 01:00 America/New_York. That is a fact about the broker, not a preference.
ET  = ZoneInfo("America/New_York")
CONTAINERIZED = os.environ.get("YRVI_CONTAINERIZED", "0") == "1"
HEARTBEAT_FILE = BASE_DIR / "scheduler_heartbeat.json"
GATEWAY_STATUS_FILE = (
    Path("/data/gateway_status.json") if CONTAINERIZED
    else BASE_DIR / "gateway_status.json"
)
# Weekly IB Key 2FA token: IBKR invalidates it every Sunday 1:00 AM ET. The first
# gateway restart after that needs a manual IB Key phone approval; subsequent daily
# restarts run unattended until the next Sunday. We record when the token became
# active (IBC log: "autorestart file found … authentication will not be required")
# and clear it when 2FA is required again ("autorestart file not found …").
WEEKLY_TOKEN_FILE = (
    Path("/data/weekly_token_established") if CONTAINERIZED
    else BASE_DIR / "weekly_token_established"
)
# In-app alert feed (v4): every alert that goes to Discord is also persisted here so
# the dashboard has a first-class, standalone record — no dependency on Discord being
# configured or reachable. File-backed (not in-memory) because the api container
# restarts on trading-mode switches and upgrades, exactly when the history matters.
# Capped ring buffer; each box keeps its OWN feed (no cross-box aggregation by design).
ALERTS_FILE = (
    Path("/data/alerts.json") if CONTAINERIZED
    else BASE_DIR / "alerts.json"
)
# Watchdog liveness heartbeat. The api watchdog writes this after each completed
# health-check cycle; the SCHEDULER container (a separate process) reads it and pages
# Discord if it goes stale — a dead-man's switch for the case where the api-side
# watchdog itself stops producing alerts (thread died, jammed on a hung docker call,
# or the api container is down). On /data so the scheduler container can read it.
WATCHDOG_HEARTBEAT_FILE = (
    Path("/data/watchdog_heartbeat.json") if CONTAINERIZED
    else BASE_DIR / "watchdog_heartbeat.json"
)
# "Pause Trading" marker (System Control, option A). When present, the operator has
# intentionally stopped the IB Gateway + scheduler from the dashboard — so the
# watchdog must NOT try to restart the gateway or page about the gateway/scheduler
# being down (that's the expected paused state, not an outage). File-backed so it
# survives an api restart. Cleared by "Resume Trading" and by a full Restart All.
TRADING_PAUSED_FILE = (
    Path("/data/trading_paused") if CONTAINERIZED
    else BASE_DIR / "trading_paused"
)

def _trading_paused() -> bool:
    return TRADING_PAUSED_FILE.exists()
ALERTS_MAX = 200
_alerts_lock = threading.Lock()
SECRETS_SERVICE_URL = "http://secrets:8001"
# Feedback relay — the Help page's bug/feature form posts to the You Rock Club
# API, which holds the Discord webhook and forwards the message (see
# ledger_sync_api.relay_feedback in greer_project).
#
# This used to be a Discord webhook URL hardcoded right here, so feedback would
# work on a fresh box with no setup. This repo is PUBLIC: a secret scanner found
# that webhook on 2026-09-19 and Discord deleted it permanently, breaking the
# Feedback button on every box at once — and the only fix would have been
# shipping a new version to all of them. Nothing here knows a webhook URL now;
# rotating it is one env var on the relay.
#
# Boxes authenticate to the relay with the render_secret they ALREADY hold for
# the screener (a required, install-time secret), so this needed no new
# credential on the self-hosted boxes.
#
# The base is derived from RENDER_URL the same way screener.py derives its
# health URL. api.py deliberately does not import config, so the default is
# mirrored from config.RENDER_URL — keep the two in step.
FEEDBACK_RELAY_URL = os.environ.get(
    "RENDER_URL", "https://yourockclub-ledger-sync.onrender.com/api/targets/csp"
).split("/api/")[0].rstrip("/") + "/api/feedback"
# IBKR client ids: this module owns 6 (shared status poll) and 7 (diag probe) —
# see IBKR_CLIENT_ID_API_STATUS below and the registry in config.py.

# ── Watchdog ───────────────────────────────────────────────────
# Tracks how long each subsystem has been in a failed state so we
# can alert only after a persistent outage (not a transient hiccup).
_watchdog_state: dict = {
    "gateway_down_since":   None,
    "ibkr_down_since":      None,
    "scheduler_down_since": None,
    "last_gateway_alert":   None,
    "last_ibkr_alert":      None,
    "last_scheduler_alert": None,
    "ibkr_soft_restart_at": None,   # when we fired an auto soft restart this outage
    "gateway_full_restart_at": None,  # one-shot full restart this gateway-port-down episode
    "ibkr_full_restart_at":    None,  # one-shot full restart this handshake-dead episode
    "gateway_cold_restart_at": None,  # one-shot COLD restart (clears saved token) this episode
    "ibkr_cold_restart_at":    None,  # one-shot COLD restart this handshake-dead episode
    "last_full_restart_at":    None,  # cross-episode cooldown (lockout guard)
    "ibkr_restart_window_note_at": None,  # sent the "scheduled restart in progress" notice
                                          # this episode. Deliberately NOT last_ibkr_alert:
                                          # that key latches self-heal OFF until recovery.
    "gateway_restart_window_note_at": None,  # same, for the port-down path
    "ibkr_reset_hold_at": None,   # when we first held off because IBKR was mid-reset;
                                  # only used to explain a fall-through in the alert text
}
_gateway_login_status: str = "unknown"
_gateway_last_event:   str = ""
_gateway_recent_lines: list = []   # rolling buffer of relevant log lines

WATCHDOG_INTERVAL = 300   # seconds between checks
ALERT_THRESHOLD   = 600   # seconds a failure must persist before we alert

# Around the Monday execution window the normal cadence is far too slow: a wedge
# that starts minutes before the run can't be cleared in time, because the soonest
# the watchdog can act is INTERVAL + THRESHOLD (10-15 min). That is what cost the
# 2026-07-20 run — wedge at 09:50, run dead at 09:55:32, heal at 10:10. Inside the
# window we poll every minute and act after two, so the self-heal completes while
# the run is still retrying instead of a quarter-hour after it gave up.
WATCHDOG_INTERVAL_EXEC = 60
ALERT_THRESHOLD_EXEC   = 120
EXEC_WINDOW_BEFORE_MIN = 20   # window opens this far before execution_time …
EXEC_WINDOW_AFTER_MIN  = 60   # … and closes this far after it
SOFT_RESTART_GRACE = 240  # seconds to let an auto soft restart recover before paging
FULL_RESTART_GRACE = 360  # seconds to let an auto full restart recover before paging
                          # (longer than soft: a full restart re-runs login, and on
                          #  LIVE it waits on the human approving the IB Key 2FA push)
COLD_RESTART_GRACE = 420  # seconds to let a COLD restart (cleared token → fresh login)
                          # recover before paging. Longer than full: a cold login is
                          # slower than a token restore, and on LIVE waits on the 2FA push.
AUTO_RESTART_PATIENCE = 900   # seconds an outage may look like "just the nightly restart"
                              # before the watchdog stops excusing it and self-heals.
                              # A healthy restart is back in 30-60s; even a slow Intel box
                              # re-logs in well inside 15 min. Past that it is a real fault,
                              # NOT the scheduled restart, and must be treated as one.
                              # Without this bound the auto-restart window disarmed
                              # self-heal for the whole episode: on 2026-08-16 two boxes
                              # wedged at ~00:11, inside the 11:59 PM window, and sat down
                              # for 30.5h and 35h with only a "this is likely the scheduled
                              # daily restart" notice. The 35h outage swallowed that box's
                              # Monday 08-17 CSP run.
# IBKR's OWN nightly server reset — 23:45-00:45 ET, every night, weekends included.
# Like the ET constant above this is a fact about the broker, not an operator
# preference, so it is baked in rather than added to Settings.
#
# During it the gateway stays logged in and its API port stays OPEN, but requests
# never answer, so _get_ibkr_data() blocks past IBKR_PROBE_TIMEOUT and every later
# poll reports "previous IBKR probe still running". The watchdog used to read that
# as a wedge and run its self-heal ladder against a scheduled outage. On a soft
# restart it appeared to work — but only because the window ended on its own. When
# the restarts landed while IBKR was still resetting, nothing could clear it, each
# escalation forced a FRESH login, and on live that means an IB Key 2FA push at
# ~9:50 PM: on 2026-09-04 four pushes went unanswered and the live box sat down for
# 896 min (14.9 h). Paper never showed the damage because a full restart there
# re-logs in with no 2FA.
#
# Confirmed IBKR-side on 2026-09-07: the live box and the paper box — different
# Macs, accounts, gateways, login sessions and independently-drifting poll grids —
# fired within the 300s poll grid on 12 of 13 nights (median 39s), and on 08-28
# BOTH ran ~15 min late together, 17s apart. They also sit on DIFFERENT
# auto_restart_time settings (11:59 PM vs 07:00 AM), which rules out the gateway's
# own restart as the cause.
IBKR_RESET_START_ET = (23, 45)
IBKR_RESET_END_ET   = (0, 45)
IBKR_RESET_PATIENCE = 1800  # seconds an outage may be excused as "just IBKR's nightly
                            # reset" before the watchdog stops holding off and treats
                            # it as a real fault. Bounded for the same reason
                            # AUTO_RESTART_PATIENCE is: an unbounded excuse turns a
                            # blip into a multi-day outage. The window itself is 60
                            # min, so this cannot mask a fault beyond its own end.

FULL_RESTART_COOLDOWN = 1800  # min seconds between auto full restarts of the gateway.
                              # Lockout guard: combined with the one-shot-per-episode
                              # cap, the watchdog can never loop fresh logins into an
                              # IBKR account lockout.

# Ports that mean a LIVE IBKR session (vs paper: 4002/4004). A full restart forces a
# fresh login, which on live triggers an IB Key 2FA push the human must approve.
_LIVE_IBKR_PORTS = (4001, 4003)


# ── docker compose invocation ────────────────────────────────────
# .env.compose is install-time only (host ports + image tag) and is OPTIONAL:
# everything it can set has a compose default, so an operator may delete it once
# the app is installed. `docker compose --env-file <missing>` is a hard error,
# so the flag is passed only when the file is actually present.
#
# The api sees the host repo mounted at /host_repo; an operator running the
# fallback command by hand is in the repo root, hence the two different paths.
_HOST_ENV_FILE = "/host_repo/.env.compose"


def _compose_argv(*args: str) -> list:
    """argv for `docker compose …`, including --env-file only if it exists."""
    argv = ["docker", "compose"]
    try:
        if Path(_HOST_ENV_FILE).exists():
            argv += ["--env-file", _HOST_ENV_FILE]
    except Exception:
        pass
    return argv + list(args)


def _compose_hint(*args: str) -> str:
    """The same command as a copy-pasteable string for operator-facing hints.

    Kept in sync with _compose_argv so we never tell an operator to run a
    command that would fail on their box with 'couldn't find env file'.
    """
    prefix = "docker compose"
    try:
        if Path(_HOST_ENV_FILE).exists():
            prefix += " --env-file .env.compose"
    except Exception:
        pass
    return f"{prefix} {' '.join(args)}"


# Operator-facing recovery hint appended to gateway pages. The dashboard button
# works for a non-technical operator on any OS (one click → POST /api/gateway/restart,
# which the api container runs via docker.sock). The docker command stays as a
# fallback for advanced users or when the dashboard itself is unreachable.
_MANUAL_RESTART_HINT = (
    "🔧 **Fix:** open the dashboard → **Help** → **Restart Gateway** (one click; "
    "live re-login needs the IB Key 2FA push). To see the Gateway screen itself, "
    "use **Help** → **View Gateway**.\n"
    f"🔴 Advanced/fallback: `{_compose_hint('restart', 'ib_gateway')}`"
)

# Auto-restart suppression: read the gateway's configured restart time and
# suppress gateway/IBKR alerts for this many seconds after it fires.
# Avoids false alarms on slower machines that take longer to log back in.
# Env vars are fallbacks; settings.json values take precedence and update live.
_AUTO_RESTART_TIME_ENV     = os.environ.get("AUTO_RESTART_TIME", "11:59 PM").strip()
_AUTO_RESTART_SUPPRESS_ENV = int(os.environ.get("AUTO_RESTART_SUPPRESS_SECS", "1800"))


def _in_auto_restart_window(now: datetime) -> bool:
    """Return True if now falls within the post-restart suppression window."""
    try:
        cfg = load_settings()
        time_str     = (cfg.get("auto_restart_time") or _AUTO_RESTART_TIME_ENV).strip()
        suppress_sec = int(cfg.get("auto_restart_suppress_mins",
                                   _AUTO_RESTART_SUPPRESS_ENV // 60)) * 60
        t = datetime.strptime(time_str, "%I:%M %p").time()
        for delta_days in (0, -1):
            restart_dt = now.replace(
                hour=t.hour, minute=t.minute, second=0, microsecond=0
            ) + timedelta(days=delta_days)
            elapsed = (now - restart_dt).total_seconds()
            if -120 <= elapsed <= suppress_sec:
                return True
        return False
    except Exception:
        return False

def _in_ibkr_reset_window(now: datetime) -> bool:
    """Return True during IBKR's nightly server reset (see IBKR_RESET_* above).

    Distinct from _in_auto_restart_window(), which covers OUR gateway's configured
    restart: that one is operator-set and read from settings, this one is IBKR's and
    is fixed in Eastern time regardless of where the box sits.
    """
    try:
        et = now.astimezone(ET)
        sh, sm = IBKR_RESET_START_ET
        eh, em = IBKR_RESET_END_ET
        start = et.replace(hour=sh, minute=sm, second=0, microsecond=0)
        end   = et.replace(hour=eh, minute=em, second=0, microsecond=0)
        if (sh, sm) <= (eh, em):          # window inside one ET day
            return start <= et <= end
        return et >= start or et <= end   # window straddles ET midnight
    except Exception:
        return False


def _restart_window_excuse_holds(now: datetime, down_sec: float) -> bool:
    """True while an outage may still be excused as the gateway's OWN scheduled restart.

    The window plus AUTO_RESTART_PATIENCE was not enough on its own. A restart that
    is genuinely in progress leaves IBC's command server answering — it comes back
    with the relaunched JVM. A JVM that WEDGED during its restart keeps its sockets
    bound and stops servicing them, so the command server goes silent. That is not a
    gateway cycling normally, and waiting out the patience bound only delays the one
    remedy that works (a container restart), because the soft path runs inside the
    frozen process by construction.

    Observed on the paper box, whose 07:00 AM scheduled restart wedges the gateway
    most days: 2026-09-02 07:44 the probe returned hung and the full restart that
    followed recovered it immediately — ten minutes of the patience hold-off had
    already been spent excusing a JVM that was never coming back on its own.

    Only "hung" defeats the excuse. "unknown" (docker exec itself failed, e.g. the
    container is down) deliberately does NOT: an unreadable probe is not evidence,
    and the safe reading of no evidence is to keep waiting.
    """
    if not _in_auto_restart_window(now) or down_sec >= AUTO_RESTART_PATIENCE:
        return False
    if _ibc_command_server_state() == "hung":
        print("[api/watchdog] inside the auto-restart window, but IBC's command server "
              "is hung — the JVM is wedged, not cycling; not excusing this outage")
        return False
    return True


app = FastAPI(title="YRVI Dashboard API")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── File helpers ──────────────────────────────────────────────

def load_settings() -> dict:
    defaults: dict = {}
    if SETTINGS_DEFAULT_FILE.exists():
        try:
            defaults = json.loads(SETTINGS_DEFAULT_FILE.read_text())
        except Exception:
            pass
    if SETTINGS_FILE.exists():
        try:
            user = json.loads(SETTINGS_FILE.read_text())
            return {**defaults, **user}
        except Exception:
            pass
    return defaults

def save_settings(data: dict) -> None:
    SETTINGS_FILE.write_text(json.dumps(data, indent=2))

def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}

def load_ytd() -> dict:
    try:
        return json.loads(YTD_FILE.read_text())
    except Exception:
        return {"weeks": [], "total_premium": 0.0, "weeks_traded": 0,
                "best_week": None, "worst_week": None}

def load_trade_log() -> list:
    try:
        return json.loads(TRADE_LOG_FILE.read_text())
    except Exception:
        return []


def _cc_trade_log_index(trade_log: list) -> dict:
    """{(symbol, expiry, strike): record} for short CALLS only, keys normalized
    so a holding's current_cc_* (which come back from IBKR as str/float) match
    whatever the writer happened to store."""
    index = {}
    for rec in trade_log:
        if rec.get("right") != "C":
            continue
        try:
            index[(rec.get("symbol"), str(rec.get("expiry")), float(rec.get("strike")))] = rec
        except (TypeError, ValueError):
            continue
    return index


def _enrich_wheel_holding(h: dict, cc_index: dict) -> dict:
    """Attach the open covered call's entry snapshot to a wheel holding, so the
    wheel card can show what the CSP card shows: contracts, buffer, entry price,
    yield, entry delta/IV and fill-vs-quote.

    Keyed on the CC's own trade_log record (ticker + expiry + strike), NOT stored
    on the holding — a holding whose CC expired, rolled or belongs to a new
    assignment cycle then shows "—" instead of the dead cycle's numbers, which is
    exactly the bug #173 fixed for cc_status/weeks_held.
    """
    strike = h.get("current_cc_strike")
    expiry = h.get("current_cc_expiry")
    shares = h.get("shares") or 0
    # Decisions use net_cost, P&L uses the strike basis (#88) — the CC's yield is
    # a decision-side number: what the capital in the shares is earning.
    basis  = h.get("net_cost") or h.get("assigned_strike") or 0.0

    tl = {}
    if strike is not None and expiry:
        try:
            tl = cc_index.get((h.get("ticker"), str(expiry), float(strike))) or {}
        except (TypeError, ValueError):
            tl = {}

    entry_price = tl.get("stock_price_at_entry")
    # Buffer for a call is headroom ABOVE the stock before the shares are called
    # away — (K − px)/px, matching liveBuffer() in the dashboard. Computed from
    # prices here rather than read from buffer_pct_at_entry, which was logged in
    # the put convention before v5.2.125.
    px = entry_price or h.get("current_price")
    buffer_pct = None
    if px and strike is not None:
        try:
            buffer_pct = round(((float(strike) - px) / px) * 100, 2)
        except (TypeError, ValueError, ZeroDivisionError):
            buffer_pct = None

    fill_price = tl.get("premium_per_contract")
    contracts  = h.get("cc_contracts") or tl.get("contracts")
    premium    = h.get("current_cc_premium") or tl.get("total_premium")
    # Per-contract premium when no fill was logged (an adopted CC, or one written
    # before the fill price was recorded): back it out of the booked premium.
    if fill_price is None and premium and contracts:
        try:
            fill_price = round(premium / contracts / 100, 2)
        except (TypeError, ValueError, ZeroDivisionError):
            fill_price = None

    yield_pct = round(fill_price / basis * 100, 4) if (fill_price and basis) else None

    return {
        **h,
        "cc_delta_at_entry":       tl.get("delta_at_entry"),
        "cc_iv_at_entry":          tl.get("iv_at_entry"),
        "cc_stock_price_at_entry": entry_price,
        "cc_buffer_pct":           buffer_pct,
        "cc_fill_price":           fill_price,
        "cc_ref_mid":              tl.get("ref_mid_at_entry"),
        "cc_order_type":           tl.get("order_type"),
        "cc_entry_date":           tl.get("entry_date"),
        "cc_yield_pct":            yield_pct,
        "cc_capital_held":         round(shares * basis, 2) if (shares and basis) else 0.0,
    }


def _backfill_trade_log() -> None:
    """One-time backfill of trade_log.json from state.json on first run.

    Matches positions to executions by ticker, reconstructs records only when
    fill_price is known. Skips any entry that can't be fully recovered.
    """
    if TRADE_LOG_FILE.exists() and TRADE_LOG_FILE.stat().st_size > 2:
        return  # already populated

    state = load_state()
    positions  = state.get("positions", [])
    executions = state.get("executions", [])
    if not positions or not executions:
        return

    exec_map = {e.get("ticker"): e for e in executions if e.get("ticker")}
    entries = []

    for pos in positions:
        ticker = pos.get("ticker")
        if not ticker:
            continue
        ex = exec_map.get(ticker, {})
        if ex.get("status") not in ("filled", "dry_run", "partial_fill"):
            continue
        fill_price = ex.get("fill_price")
        if fill_price is None:
            continue

        expiry_raw  = pos.get("expiry", "")
        expiry_fmt  = None
        try:
            from datetime import datetime as _dt
            expiry_fmt = _dt.strptime(expiry_raw, "%a, %d %b %Y %H:%M:%S %Z").strftime("%Y%m%d")
        except Exception:
            continue  # unparseable expiry — skip

        strike      = pos.get("strike")
        delta       = pos.get("delta")
        iv          = pos.get("iv_atm")
        stock_price = pos.get("latest_price")
        contracts   = pos.get("contracts")
        premium_col = ex.get("premium_collected")

        entries.append({
            "symbol":               ticker,
            "expiry":               expiry_fmt,
            "strike":               float(strike) if strike is not None else None,
            "right":                "P",
            "entry_date":           ex.get("timestamp"),
            "delta_at_entry":       round(delta, 4) if delta is not None else None,
            "iv_at_entry":          round(iv, 4) if iv is not None else None,
            "buffer_pct_at_entry":  round(((stock_price - strike) / stock_price) * 100, 2)
                                    if stock_price and strike else None,
            "premium_per_contract": fill_price,
            "contracts":            contracts,
            "total_premium":        premium_col,
        })

    if entries:
        try:
            TRADE_LOG_FILE.write_text(json.dumps(entries, indent=2))
            logger.info(f"trade_log.json backfilled with {len(entries)} record(s) from state.json")
        except Exception as e:
            logger.warning(f"trade_log.json backfill write failed: {e}")

# ── IBKR helpers ──────────────────────────────────────────────

_ibkr_cache: dict = {"data": None, "ts": 0.0}
IBKR_CACHE_TTL = 30.0

# ── IBKR client ids (registry lives in config.py; defined here because api.py
# deliberately does not import config) ────────────────────────────────────────
IBKR_CLIENT_ID_API_STATUS = 6   # dashboard status/positions poll
IBKR_CLIENT_ID_API_DIAG   = 7   # diagnostics probe (SPY quote)

# One reusable connection, guarded by one lock.
#
# This used to open a BRAND-NEW connection with `random.randint(100, 999)` on
# every cache miss. Root-caused 2026-08-17: IB Gateway keeps per-clientId state
# for the life of the JVM (the "Client NNN" tabs, each with a log buffer), so a
# fresh random id every 30s accumulated ~1000 retained registrations over ~10
# hours, filled the 768MB heap, and put G1 into a death spiral. The JVM stayed
# alive but stopped accepting sockets — which killed the API port AND the IBC
# command server, so even the watchdog's soft restart couldn't clear it. YRVIP
# wedged on that ~10h cycle, twice a day, for weeks.
#
# Three things fix it and all three matter:
#   1. a STABLE client id, so the gateway sees one client instead of hundreds
#   2. a PERSISTENT connection, so a poll is a request rather than a new session
#   3. a LOCK with a double-checked cache read, so concurrent endpoints
#      (/api/status, /api/positions, …) can't stampede past a cache miss and
#      open several connections at once
_ibkr_lock = threading.RLock()
_ibkr_conn: dict = {"ib": None, "loop": None}


def _cancel_pnl_singles(ib, acct: str, pnl_reqs: list) -> None:
    """Best-effort cancel of per-position PnLSingle streams. Harmless if already
    cancelled; on a persistent connection an uncancelled stream would otherwise
    stack up on every 30s poll — trading the old client-id leak for a new one."""
    if ib is None or not acct:
        return
    for con_id, _stream in pnl_reqs or []:
        try:
            ib.cancelPnLSingle(acct, "", con_id)
        except Exception:
            pass


def _drop_ibkr_connection() -> None:
    """Tear down the shared connection so the next call rebuilds it. Call this on
    ANY error — a half-dead IB object is worse than no object. Caller holds the lock."""
    ib = _ibkr_conn.get("ib")
    if ib is not None:
        try:
            ib.disconnect()
        except Exception:
            pass
    _ibkr_conn["ib"] = None
    _ibkr_conn["loop"] = None


def _ibkr_connection(host: str, port: int):
    """Return a live shared IB connection, building one if needed.

    Caller MUST hold _ibkr_lock: ib_insync is not thread-safe, and the connection
    is bound to the event loop it was created on. Serializing on the lock and
    re-installing that loop on the calling thread each time keeps every use
    single-threaded even though uvicorn dispatches endpoints across a threadpool.

    The gateway gets restarted out from under us (watchdog, nightly auto-restart),
    so isConnected() is checked every time rather than trusting the cached object.
    """
    ib = _ibkr_conn.get("ib")
    loop = _ibkr_conn.get("loop")
    if ib is not None and loop is not None:
        try:
            if ib.isConnected():
                asyncio.set_event_loop(loop)
                return ib
        except Exception:
            pass
        print("[api] shared IBKR connection went stale — reconnecting")
    _drop_ibkr_connection()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    from ib_insync import IB
    ib = IB()
    print(f"[api] IBKR connect → {host}:{port} clientId={IBKR_CLIENT_ID_API_STATUS} (shared)")
    ib.connect(host, port, clientId=IBKR_CLIENT_ID_API_STATUS, timeout=10, readonly=False)
    _ibkr_conn["ib"] = ib
    _ibkr_conn["loop"] = loop
    return ib

_ACCT_TAGS = (
    "NetLiquidation,SettledCash,UnrealizedPnL,"
    "RealizedPnL,MaintenanceMargin,ExcessLiquidity,BuyingPower"
)
_TAG_KEY = {
    "NetLiquidation":   "account_value",
    "BuyingPower":      "buying_power",
    "SettledCash":      "settled_cash",
    "UnrealizedPnL":    "unrealized_pnl",
    "RealizedPnL":      "realized_pnl",
    "MaintenanceMargin":"maintenance_margin",
    "ExcessLiquidity":  "excess_liquidity",
}

def _safe_float(val, ndigits: int = 2):
    """Convert IBKR values to float, returning None for NaN / sentinel values."""
    try:
        f = float(val)
        if f != f or abs(f) > 1e15:   # NaN or IBKR's 1e308 "unavailable" sentinel
            return None
        return round(f, ndigits)
    except (TypeError, ValueError):
        return None

def _live_ready() -> dict:
    missing = []
    for secret_name, placeholder in LIVE_REQUIRED_SECRETS.items():
        val = get_secret(secret_name)
        if not val or val == placeholder:
            missing.append(secret_name)
    account_live = get_secret("account_live")
    placeholder_account = LIVE_REQUIRED_SECRETS["account_live"]
    masked = (account_live[0] + "****") if (account_live and account_live != placeholder_account) else ""
    return {"ready": len(missing) == 0, "missing": missing, "account_masked": masked}

def _update_ibc_config(username: str, password: str, mode: str, port: int) -> None:
    if not IBC_CONFIG_FILE.exists():
        return
    content = IBC_CONFIG_FILE.read_text()
    content = re.sub(r'^IbLoginId=.*$', f'IbLoginId={username}', content, flags=re.MULTILINE)
    content = re.sub(r'^IbPassword=.*$', f'IbPassword={password}', content, flags=re.MULTILINE)
    content = re.sub(r'^TradingMode=.*$', f'TradingMode={mode}', content, flags=re.MULTILINE)
    content = re.sub(r'^ForceTwsApiPort=.*$', f'ForceTwsApiPort={port}', content, flags=re.MULTILINE)
    IBC_CONFIG_FILE.write_text(content)

def _restart_ibgateway() -> None:
    subprocess.run(
        ["docker", "restart", "ib_gateway"],
        capture_output=True, text=True, timeout=60,
    )


# Port the IBC command server listens on inside the gateway container (enabled on
# loopback by the gateway entrypoint). Sending "RESTART" to it triggers the same
# soft restart as the nightly AutoRestartTime: the gateway relaunches reusing its
# authenticated session token, so there is NO re-login and NO 2FA. That's what lets
# the watchdog self-heal a wedged API listener (port open, handshake dead) without
# paging a human or risking a 2FA lockout on the live account — unlike a full
# `docker restart`, which forces a fresh login.
IBC_COMMAND_PORT = int(os.environ.get("IBC_COMMAND_PORT", "7462"))


def _get_gateway_tws_version():
    """Read the gateway's TWS/Gateway build version (e.g. '10.48.1b') from the
    ib_gateway container's env (TWS_MAJOR_VRSN) via docker inspect.

    The IBKR API only exposes the protocol serverVersion, not the Gateway build,
    so we read it from the container image's env. Using `docker inspect` rather
    than `docker exec` means it works even when the container is stopped — which
    is exactly when a version skew (exit-4) would have you wanting to see it.
    Best-effort: returns None if docker is unavailable or the var isn't set.
    """
    try:
        result = subprocess.run(
            ["docker", "inspect", "-f",
             "{{range .Config.Env}}{{println .}}{{end}}", "ib_gateway"],
            capture_output=True, text=True, timeout=10,
        )
        for line in (result.stdout or "").splitlines():
            if line.startswith("TWS_MAJOR_VRSN="):
                return line.split("=", 1)[1].strip() or None
    except Exception as e:
        print(f"[api/diag] could not read gateway TWS version: {e}")
    return None


# A command IBC does not implement. Its command server answers unknown input with
# "ERROR Command invalid", which is the point: it proves the server is listening AND
# servicing requests without asking it to do anything.
_IBC_PROBE_COMMAND = "YRVIPROBE"


def _ibc_command_server_state(timeout_sec: int = 2) -> str:
    """Is IBC's command server answering? → "alive" | "hung" | "absent" | "unknown".

    This distinction decides whether a soft restart is even possible, because IBC's
    command server runs INSIDE THE GATEWAY'S JVM — the same JVM as the API listener.
    When that process wedges it keeps its sockets bound but stops servicing them, so
    the command server goes silent right along with the API. A soft restart then
    cannot work by construction: the thing asked to perform it is inside the frozen
    process. Only a container restart clears that.

    Verified on a healthy dev gateway 2026-07-20: the probe returns "ERROR Command
    invalid" in milliseconds. During that morning's wedge on the paper box the same
    call returned empty — connected, never answered — while socat's connect to the
    API port timed out rather than being refused. Both are the signature of a live
    process that has stopped calling accept().

    Cheap enough (a couple of seconds, worst case) to run before every soft attempt.
    """
    try:
        result = subprocess.run(
            ["docker", "exec", "ib_gateway", "sh", "-c",
             f"printf '{_IBC_PROBE_COMMAND}\\n' | socat -T{timeout_sec} - "
             f"TCP:127.0.0.1:{IBC_COMMAND_PORT},connect-timeout={timeout_sec}"],
            capture_output=True, text=True, timeout=timeout_sec + 10,
        )
        out = ((result.stdout or "") + (result.stderr or "")).strip()
    except Exception as e:
        print(f"[api/ibc-probe] probe failed: {e}")
        return "unknown"

    low = out.lower()
    if not out:
        # Connected, then silence until socat's own timeout — the wedge signature.
        state = "hung"
    elif "refused" in low or "no route" in low:
        # Nothing bound: an older image, or the command server was never enabled.
        state = "absent"
    elif "timed out" in low or "timeout" in low:
        # connect() itself never completed — backlog full because nothing accepts.
        state = "hung"
    else:
        state = "alive"
    print(f"[api/ibc-probe] command server → {state} ({out[:120]!r})")
    return state


def _soft_restart_ibgateway() -> tuple:
    """Ask IBC for an on-demand soft restart. Returns (accepted, reason).

    `reason` is one of "accepted" | "hung" | "absent" | "unknown" | "rejected", so
    callers can say WHY they are escalating instead of collapsing every failure into
    a bare False. That mattered on 2026-07-20: the soft restart returned an empty
    reply and the log recorded only `accepted=False`, which read as a broken soft
    path when the real cause was a hung JVM that no soft restart could ever fix.

    Probes first and does not even attempt the RESTART unless the command server is
    answering — when the JVM is hung, sending it is a guaranteed ~20s of nothing
    before the caller escalates anyway.

    IBC answers an accepted RESTART with one or more lines each prefixed "OK":

        OK RESTART in progress
        OK RESTART at 09:24 PM

    Match on that prefix, not the wording. This once looked for the literal
    "Restarting", which IBC never sends (it says "RESTART", uppercase), so every
    accepted soft restart was misread as a failure and the caller escalated to a full
    restart that wiped the session and forced a fresh login — on live, an IB Key 2FA
    push. That turned a routine wedge into a 26-hour outage on 2026-07-17.
    """
    state = _ibc_command_server_state()
    if state != "alive":
        print(f"[api/watchdog] skipping soft restart — command server {state}"
              + (" (JVM wedged; only a full restart can clear it)"
                 if state == "hung" else ""))
        return False, state

    try:
        result = subprocess.run(
            ["docker", "exec", "ib_gateway", "sh", "-c",
             f"printf 'RESTART\\n' | socat -T5 - "
             f"TCP:127.0.0.1:{IBC_COMMAND_PORT},connect-timeout=5"],
            capture_output=True, text=True, timeout=20,
        )
        out = ((result.stdout or "") + (result.stderr or "")).strip()
        accepted = any(l.strip().upper().startswith("OK")
                       for l in out.splitlines() if l.strip())
        print(f"[api/watchdog] IBC soft restart → {out!r} (accepted={accepted})")
        return accepted, ("accepted" if accepted else "rejected")
    except Exception as e:
        print(f"[api/watchdog] IBC soft restart failed: {e}")
        return False, "unknown"


def _full_restart_ibgateway() -> bool:
    """Full restart of the gateway container — re-runs IBC's login from scratch.

    Unlike the soft restart (which reuses the authenticated session token), this
    forces a FRESH login by relaunching the container, which is the only thing that
    clears IBKR's routine "security tokens … have expired … please manually enter
    your username and password" dialog. That dialog leaves the API port refused and
    the gateway LOGGED_OUT; the dead session token can't be reused, so a soft restart
    just relaunches into the same dialog. A fresh login completes automatically on
    PAPER (no 2FA) and waits on an IB Key 2FA approval on LIVE.

    Scope is the gateway container only — never the whole stack — because the watchdog
    runs inside the api container and must stay alive to confirm recovery or escalate.

    If the in-place `docker restart` fails — e.g. the container is wedged mid-stop, so
    the restart hangs and times out ("Restart failed") — escalate to a compose recreate
    (`_recreate_ibgateway`), the stronger container replacement that cleared the
    2026-07-21 wedge by hand. Returns True if EITHER the restart or the recreate brought
    the container back.
    """
    try:
        result = subprocess.run(
            ["docker", "restart", "ib_gateway"],
            capture_output=True, text=True, timeout=90,
        )
        ok = result.returncode == 0
        print(f"[api/watchdog] full gateway restart → rc={result.returncode} "
              f"{(result.stderr or '').strip()!r} (ok={ok})")
        if ok:
            return True
        print("[api/watchdog] docker restart did not succeed — escalating to compose recreate")
    except Exception as e:
        print(f"[api/watchdog] full gateway restart failed: {e} — escalating to compose recreate")
    # A plain restart couldn't clear it → recreate the container from scratch.
    return _recreate_ibgateway()


def _recreate_ibgateway() -> bool:
    """Recreate the gateway container via `docker compose up -d --force-recreate`.

    The escalation for when an in-place `docker restart` can't clear the container —
    it's wedged mid-stop, so `docker restart` hangs and times out. A compose recreate
    tears the stuck container down and stands up a fresh one from the SAME image and
    the persistent /data + settings volumes (no data loss), which clears a
    container-level wedge that a restart cannot.

    This is the recovery that worked by hand on 2026-07-21: the Restart button's
    `docker restart ib_gateway` returned "Restart failed", but relaunching via the
    Startup dock icon — which runs `docker compose up -d` — brought the gateway back.
    The watchdog's only tool had been `docker restart`, so it could never self-heal
    that class of wedge; this closes the gap.

    --no-build reuses the existing image (fast, and can't fail on a rebuild);
    --force-recreate guarantees the stuck container is replaced, not left in place.
    """
    try:
        result = subprocess.run(
            _compose_argv("up", "-d", "--force-recreate", "--no-build", "ib_gateway"),
            cwd="/host_repo", capture_output=True, text=True, timeout=120,
        )
        ok = result.returncode == 0
        print(f"[api/watchdog] gateway compose recreate → rc={result.returncode} "
              f"{(result.stderr or '').strip()[:200]!r} (ok={ok})")
        return ok
    except Exception as e:
        print(f"[api/watchdog] gateway compose recreate failed: {e}")
        return False


# Path inside the ib_gateway container to IBKR's launch settings — the auto-restart
# "restore the saved session token on next launch" flag (`[Logon] Restart=OK`) lives here.
_GATEWAY_JTS_INI = "/home/ibgateway/Jts/jts.ini"


def _clear_gateway_autorestart_state() -> bool:
    """Clear IB Gateway's "restore saved session" flag so the NEXT start does a fresh
    credentialed login instead of trying to restore the saved token.

    After IBKR's weekly token reset (Sun 01:00 ET) the saved session token is dead.
    On a plain `docker restart`, IB Gateway sees `[Logon] Restart=OK` in jts.ini and
    enters "auto-restart mode: restoring session token" — restoring the EXPIRED token,
    which the server rejects ("security tokens … have expired … please manually enter
    your username and password"), parking the gateway on the login dialog indefinitely
    (the JVM stays up logging `instance of control is not created yet`). Every subsequent
    plain restart restores the same dead token and re-parks. Removing `Restart=OK` takes
    the gateway out of restore-mode, so it does a normal cold login (username/password
    from IBC config → a fresh valid token). Root-caused and proven on yrvip 2026-07-28.

    Note: this deliberately does NOT delete the encrypted token blob `<userdir>/ibg.tmp`.
    `Restart=OK` is the restore trigger; with it gone the gateway never consults the
    token, so the blob is harmless. An earlier version also `find … -name ibg.tmp
    -delete`d it, which was unnecessary — and deleting IB Gateway's own encrypted state
    files is exactly the kind of thing that risks a "trouble loading settings" corruption
    later, so we don't touch it.

    Best-effort: returns True if the docker exec ran (the container is up when parked
    on the dialog). The gateway rewrites `Restart=OK` on its next real auto-restart, so
    this only affects the immediately-following start.
    """
    try:
        result = subprocess.run(
            ["docker", "exec", "ib_gateway", "sh", "-c",
             f"sed -i '/^Restart=OK/d' {_GATEWAY_JTS_INI} 2>/dev/null; "
             f"echo cleared"],
            capture_output=True, text=True, timeout=20,
        )
        ok = result.returncode == 0
        print(f"[api/watchdog] clear gateway auto-restart state → rc={result.returncode} "
              f"{(result.stdout or '').strip()!r} (ok={ok})")
        return ok
    except Exception as e:
        print(f"[api/watchdog] could not clear gateway auto-restart state: {e}")
        return False


def _cold_restart_ibgateway() -> bool:
    """Force a fresh cold login: clear the saved auto-restart token, then full-restart.

    The escalation for a gateway wedged on the routine weekly token-expiry dialog,
    where a plain full restart just restores the same dead token and re-parks. Fire it
    only AFTER a normal full restart has failed to recover — so a routine wedge (whose
    token is still valid) is never needlessly forced into a fresh login (an IB Key 2FA
    push on LIVE). Returns True if the restart was accepted; recovery is confirmed later
    by the grace-wait branch.
    """
    _clear_gateway_autorestart_state()  # best-effort; safe even if it no-ops
    return _full_restart_ibgateway()


def _write_watchdog_heartbeat() -> None:
    """Record that the watchdog completed a full health-check cycle.

    The scheduler container reads this and pages Discord if it goes stale — a
    dead-man's switch for when the api watchdog itself stops producing alerts (thread
    died, jammed on a hung docker call, or the api container is down). On 2026-07-21 a
    box sat wedged for hours with the api-side monitoring silent and nothing paged the
    operator; this closes that gap.
    """
    try:
        WATCHDOG_HEARTBEAT_FILE.write_text(json.dumps(
            {"timestamp": datetime.now(PST).isoformat()}
        ))
    except Exception as e:
        print(f"[api/watchdog] could not write heartbeat: {e}")


def _full_restart_in_cooldown(now: datetime) -> bool:
    """True if a full restart fired too recently (cross-episode lockout guard)."""
    last = _watchdog_state.get("last_full_restart_at")
    return last is not None and (now - last).total_seconds() < FULL_RESTART_COOLDOWN


def _restart_scheduler() -> None:
    # Plain restart re-runs the shared entrypoint, which re-reads the durable
    # /data/gw_trading_mode file and re-derives IBKR_PORT. Mirrors the gateway:
    # both containers take the trading mode from the same persisted file rather
    # than from .env.compose (which upgrades reset to paper/4004).
    subprocess.run(
        ["docker", "restart", "yrvi-scheduler-1"],
        capture_output=True, text=True, timeout=60,
    )


def _restart_api_self() -> None:
    # The api process reads IBKR_PORT/TRADING_MODE once at import (config.py),
    # so a trading-mode switch only takes effect after the api restarts and the
    # shared entrypoint re-derives them from /data/gw_trading_mode. The api can't
    # restart itself synchronously (the docker restart kills this process before
    # the HTTP response is sent), so this runs as a BackgroundTask: a brief sleep
    # lets the response flush to the client, then we ask the daemon to restart us.
    # Once the daemon receives the request it tears down and recreates the
    # container independently, even though this process dies mid-call.
    import time
    time.sleep(1.5)
    subprocess.run(
        ["docker", "restart", "yrvi-api-1"],
        capture_output=True, text=True, timeout=60,
    )

# ── Watchdog helpers ───────────────────────────────────────────

def _alert_severity(message: str) -> str:
    """Derive a severity from the leading emoji every alert already carries.

    Keeps the in-app feed colour/priority in sync with the Discord convention
    without threading a separate severity arg through all ~24 call sites.
    """
    msg = message.lstrip()
    if msg.startswith("✅"):
        return "resolved"
    if msg[:1] in ("🚨", "❌", "🔒"):
        return "critical"
    if msg[:1] in ("🔄", "⚠"):
        return "warning"
    return "info"


def _record_alert(message: str) -> None:
    """Append an alert to the persisted in-app feed (capped ring buffer).

    Thread-safe: called from the watchdog background thread and (via
    _send_discord_alert) from request handlers. Best-effort — a feed write must
    never break the alert path, so all errors are swallowed with a log line.
    """
    try:
        with _alerts_lock:
            alerts: list = []
            if ALERTS_FILE.exists():
                try:
                    alerts = json.loads(ALERTS_FILE.read_text())
                except Exception:
                    alerts = []
            next_id = (alerts[-1].get("id", 0) + 1) if alerts else 1
            alerts.append({
                "id":       next_id,
                "ts":       datetime.now(PST).isoformat(),
                "severity": _alert_severity(message),
                "message":  message,
            })
            if len(alerts) > ALERTS_MAX:
                alerts = alerts[-ALERTS_MAX:]
            # Atomic write so a concurrent reader never sees a half-written file.
            tmp = ALERTS_FILE.with_name(ALERTS_FILE.name + ".tmp")
            tmp.write_text(json.dumps(alerts))
            tmp.replace(ALERTS_FILE)
    except Exception as e:
        print(f"[api/alerts] failed to record alert: {e}")


def _send_discord_alert(message: str) -> None:
    """Post an alert to the in-app feed AND the main Discord webhook.

    The in-app record happens first and unconditionally, so the dashboard feed
    works even when Discord isn't configured or is unreachable. The Discord post
    no-ops if no webhook is set.
    """
    _record_alert(message)
    try:
        webhook_url = _read_secret_or_env("discord_webhook_url", "DISCORD_WEBHOOK_URL")
        if not webhook_url:
            return
        version_file = BASE_DIR / "VERSION"
        version = version_file.read_text().strip() if version_file.exists() else "unknown"
        full_message = f"{message}\n-# v{version}"
        import requests as req
        req.post(webhook_url, json={"content": full_message}, timeout=5)
    except Exception as e:
        print(f"[api/watchdog] Discord alert failed: {e}")


def _in_execution_window(now: datetime) -> bool:
    """True on the week's trading day around execution_time, when a wedge is costly.

    Scoped to the day the Monday pipeline actually runs (which shifts to Tuesday on a
    holiday) so the tighter cadence — and its faster restarts — applies for roughly
    80 minutes a week, not continuously.
    """
    try:
        if not is_first_trading_day_of_week(now.date()):
            return False
        exec_h, exec_m = _parse_exec_time(load_settings())
        exec_dt = now.replace(hour=exec_h, minute=exec_m, second=0, microsecond=0)
        return (exec_dt - timedelta(minutes=EXEC_WINDOW_BEFORE_MIN)
                <= now <=
                exec_dt + timedelta(minutes=EXEC_WINDOW_AFTER_MIN))
    except Exception:
        return False


def _watchdog_cadence(now: datetime) -> tuple:
    """(poll_interval, alert_threshold) in seconds for this moment."""
    if _in_execution_window(now):
        return WATCHDOG_INTERVAL_EXEC, ALERT_THRESHOLD_EXEC
    return WATCHDOG_INTERVAL, ALERT_THRESHOLD


# A healthy full IBKR fetch takes ~8s on the slowest box (Intel mini, 9 positions —
# the reqPnLSingle poll runs to near its 8s cap). 45s is >5x that, so this can never
# fire on a merely slow box; anything past it is genuinely unresponsive.
IBKR_PROBE_TIMEOUT = 45

_ibkr_probe_inflight = threading.Event()


def _probe_ibkr_bounded(settings: dict, timeout: float = IBKR_PROBE_TIMEOUT) -> dict:
    """The watchdog's view of IBKR health, bounded in time.

    The watchdog only ever reads `connected` and `error`, but it used to get them
    from _get_ibkr_data() — the FULL dashboard fetch, which takes _ibkr_lock and
    round-trips positions, per-position P&L and account summary. When the gateway
    wedges, that call blocks indefinitely, and because the heartbeat is written
    only after _watchdog_check() returns, the watchdog stopped checking in. The
    supervisor that is supposed to notice a hung gateway hung on the same gateway.

    That is what made 2026-08-24 unrecoverable. The execution-window cadence
    (poll 60s, act after 120s) exists precisely to clear a wedge while the run is
    still retrying — but it never got to run, because the thread wasn't looping.
    Recovery fell through to the 20-minute selfheal, and the Monday run had died
    22 minutes earlier.

    Running the fetch in a throwaway thread and giving up on it after `timeout`
    turns "the watchdog dies with the gateway" into "the watchdog observes that
    the gateway is unresponsive" — which is a fact it already knows how to act on,
    on its own cadence.

    A timed-out probe is reported as not-connected, which is true and is what we
    want the caller to escalate on. The abandoned thread is a daemon holding
    _ibkr_lock; it unblocks on its own when the gateway comes back. While it is
    still out there we do NOT start a second one — that would queue on the lock
    and hang the new probe too — and its mere existence is fresh evidence the
    gateway is still unresponsive.
    """
    def _unresponsive(msg: str) -> dict:
        return {**_IBKR_EMPTY, "connected": False, "error": msg}

    if _ibkr_probe_inflight.is_set():
        return _unresponsive(
            "previous IBKR probe still running — gateway unresponsive")

    holder: dict = {}

    def _work():
        try:
            holder["data"] = _get_ibkr_data(settings)
        except Exception as e:                      # mirror the old call's behaviour
            holder["error"] = e
        finally:
            _ibkr_probe_inflight.clear()

    _ibkr_probe_inflight.set()
    t = threading.Thread(target=_work, daemon=True, name="yrvi-watchdog-ibkr-probe")
    t.start()
    t.join(timeout)

    if t.is_alive():
        print(f"[api/watchdog] IBKR probe exceeded {timeout:.0f}s — treating as "
              f"unresponsive (gateway wedged); watchdog stays alive to escalate")
        return _unresponsive(f"IBKR probe exceeded {timeout:.0f}s (gateway unresponsive)")

    if "error" in holder:
        return _unresponsive(f"IBKR probe failed: {holder['error']}")
    return holder.get("data") or _unresponsive("IBKR probe returned nothing")


def _watchdog_check() -> None:
    """Check gateway and scheduler health; send Discord alerts on persistent failures."""
    now = datetime.now(PST)
    settings = load_settings()
    port = settings.get("ibkr_port", 4004)
    _, alert_threshold = _watchdog_cadence(now)

    # ── IB Gateway port reachability ─────────────────────────────
    gw_up = _gateway_running(port)

    # ── Trading intentionally paused (System Control → Pause Trading) ──
    # The gateway + scheduler are down on purpose. Do NOT auto-restart or page —
    # that would fight the operator and spam Discord. Reset the down-timers so
    # resuming later doesn't fire a bogus "recovered after N min" message.
    # Self-correcting: if the gateway is actually UP, the marker is stale (e.g. a
    # Restart All or a cold start brought everything back) — clear it and resume
    # normal supervision rather than staying silent forever.
    if _trading_paused():
        if not gw_up:
            for k in ("gateway_down_since", "last_gateway_alert", "gateway_full_restart_at",
                      "gateway_cold_restart_at", "ibkr_down_since", "last_ibkr_alert",
                      "ibkr_soft_restart_at", "ibkr_full_restart_at", "ibkr_cold_restart_at",
                      "ibkr_restart_window_note_at", "gateway_restart_window_note_at",
                      "scheduler_down_since", "last_scheduler_alert"):
                _watchdog_state[k] = None
            return
        try:
            TRADING_PAUSED_FILE.unlink(missing_ok=True)
        except Exception:
            pass
    if not gw_up:
        if _watchdog_state["gateway_down_since"] is None:
            _watchdog_state["gateway_down_since"] = now
        down_sec  = (now - _watchdog_state["gateway_down_since"]).total_seconds()
        host      = os.environ.get("IBKR_HOST", "ib_gateway")
        is_live   = port in _LIVE_IBKR_PORTS
        mins      = int(down_sec / 60)
        full_at   = _watchdog_state["gateway_full_restart_at"]

        # A refused API port with the gateway LOGGED_OUT is the signature of IBKR's
        # routine token-expiry dialog ("security tokens … have expired … manually
        # enter your username and password"). The soft restart can't clear it (the
        # session token is dead); only a FULL restart re-runs login. So self-heal
        # with one full restart, then page if it doesn't take. But some port-down
        # causes must NEVER auto-restart:
        #   • exit 4   → image/version mismatch, needs a Reset Installation
        #   • locked   → account locked; restarting risks a deeper lockout
        #   • failed   → wrong password; restarting just loops failed logins → lockout
        #   • in the auto-restart window → gateway is already cycling on its own,
        #     but only for AUTO_RESTART_PATIENCE, and only while IBC's command server
        #     still answers: a restart that hasn't come back by then is a fault, not a
        #     restart, and excusing it forever is what caused the 30h+ outages this
        #     guard is now bounded to prevent (see _restart_window_excuse_holds).
        docker_st = _get_docker_container_state()
        c_exit    = docker_st["exit_code"]
        login_st  = _gateway_login_status
        #   • in IBKR's nightly server reset → a restart cannot help (the outage is
        #     upstream) and on live it costs an unattended 2FA push; bounded by
        #     IBKR_RESET_PATIENCE for the same reason the window above is.
        no_restart = (c_exit == 4 or login_st in ("locked", "failed")
                      or _restart_window_excuse_holds(now, down_sec)
                      or (_in_ibkr_reset_window(now)
                          and down_sec < IBKR_RESET_PATIENCE))

        if (down_sec >= alert_threshold
                and _watchdog_state["last_gateway_alert"] is None
                and full_at is None):
            if not no_restart:
                # Restartable cause: fire ONE full restart this episode, gated by the
                # cross-episode cooldown (lockout guard). Don't set last_gateway_alert
                # yet — leave the escalation path open in case it doesn't recover.
                if _full_restart_in_cooldown(now):
                    _watchdog_state["last_gateway_alert"] = now
                    _send_discord_alert(
                        f"🚨 **YRVI** IB Gateway API port unreachable for {mins} min "
                        f"(`{host}:{port}`) and not logged in. Auto full-restart "
                        f"suppressed — one fired < {FULL_RESTART_COOLDOWN // 60} min ago "
                        f"(lockout guard).\n{_MANUAL_RESTART_HINT}"
                    )
                elif _full_restart_ibgateway():
                    _watchdog_state["gateway_full_restart_at"] = now
                    _watchdog_state["last_full_restart_at"]    = now
                    if is_live:
                        _send_discord_alert(
                            f"🔄 **YRVI** LIVE IB Gateway unreachable for {mins} min "
                            f"(`{host}:{port}`) — likely IBKR's routine token-expiry "
                            f"dialog. Auto-recovery: sent a full gateway restart to "
                            f"re-run login. ⚠️ **LIVE re-login needs IB Key 2FA — check "
                            f"your phone and approve.** Confirming recovery or escalating "
                            f"in ~{FULL_RESTART_GRACE // 60} min…"
                        )
                    else:
                        _send_discord_alert(
                            f"🔄 **YRVI** IB Gateway unreachable for {mins} min "
                            f"(`{host}:{port}`) — likely IBKR's routine token-expiry "
                            f"dialog. Auto-recovery: sent a full gateway restart to "
                            f"re-run login (paper logs in automatically — no 2FA). "
                            f"Confirming recovery or escalating in ~{FULL_RESTART_GRACE // 60} min…"
                        )
                else:
                    _watchdog_state["last_gateway_alert"] = now
                    _send_discord_alert(
                        f"🚨 **YRVI** IB Gateway API port unreachable for {mins} min "
                        f"(`{host}:{port}`) and not logged in. Auto full-restart could "
                        f"not be sent (docker error).\n{_MANUAL_RESTART_HINT}"
                    )
            else:
                # Non-restartable cause → targeted page, no auto-restart.
                # last_gateway_alert is latched per-branch, NOT up front: the
                # auto-restart-window branch below must leave it clear so self-heal
                # re-arms once AUTO_RESTART_PATIENCE expires.
                if c_exit == 4:
                    _watchdog_state["last_gateway_alert"] = now
                    _send_discord_alert(
                        f"🚨 **YRVI** IB Gateway version mismatch — installed Gateway version not found "
                        f"(exit code 4). The Docker image updated to a newer Gateway version.\n"
                        f"🔧 **Fix:** Open the dashboard → Help → Run Diagnostics → click **Reset Installation**. "
                        f"No CLI needed."
                    )
                elif login_st == "locked":
                    _watchdog_state["last_gateway_alert"] = now
                    _send_discord_alert(
                        f"🔒 **YRVI** IB Gateway account locked out — too many failed login attempts. "
                        f"Reset your IBKR password in Client Portal, then restart the gateway.\n"
                        f"🔴 `{_compose_hint('restart', 'ib_gateway')}`"
                    )
                elif login_st == "failed":
                    _watchdog_state["last_gateway_alert"] = now
                    _send_discord_alert(
                        f"❌ **YRVI** IB Gateway login failed — wrong IBKR username or password. "
                        f"Update credentials in the dashboard Settings page, then restart the gateway.\n"
                        f"🔴 `{_compose_hint('restart', 'ib_gateway')}`"
                    )
                elif _in_ibkr_reset_window(now):
                    # IBKR's nightly server reset. SILENT on purpose: this fires every
                    # night on every box, it is not actionable, and paging for it
                    # trained the operator to ignore the one channel that also carries
                    # real gateway faults. The stdout line keeps it observable, and if
                    # it outlasts IBKR_RESET_PATIENCE the branches above take over and
                    # page at full volume. Like the branch below it does NOT latch
                    # last_gateway_alert, so self-heal re-arms when the bound expires.
                    print(f"[api/watchdog] gateway port down {mins} min inside IBKR's "
                          f"nightly server reset — holding off self-heal "
                          f"(bound {IBKR_RESET_PATIENCE // 60} min)")
                else:  # auto-restart window, inside patience, JVM still answering
                    # Deliberately does NOT latch last_gateway_alert — that would gate
                    # the restart branch above off for the rest of the episode, so a
                    # nightly restart that never came back would never be self-healed.
                    if _watchdog_state["gateway_restart_window_note_at"] is None:
                        _watchdog_state["gateway_restart_window_note_at"] = now
                        _send_discord_alert(
                            f"🔄 **YRVI** IB Gateway API port unreachable for {mins} min "
                            f"(`{host}:{port}`). The scheduled daily restart is in progress, "
                            f"so auto-recovery is holding off briefly. If it isn't back within "
                            f"{AUTO_RESTART_PATIENCE // 60} min the watchdog will self-heal and "
                            f"report what it did — no action needed yet."
                        )
        elif (full_at is not None
                and _watchdog_state["gateway_cold_restart_at"] is None
                and _watchdog_state["last_gateway_alert"] is None
                and (now - full_at).total_seconds() >= FULL_RESTART_GRACE):
            # Full restart didn't recover it → escalate to a COLD restart (clear the
            # saved auto-restart token, force a fresh login) before paging. This clears
            # the routine weekly token-expiry park, where a plain restart just restores
            # the same dead token. One-shot per episode.
            if _cold_restart_ibgateway():
                _watchdog_state["gateway_cold_restart_at"] = now
                _watchdog_state["last_full_restart_at"]    = now
                twofa = ("; ⚠️ **LIVE re-login needs IB Key 2FA — check your phone**"
                         if is_live else " (paper — no 2FA)")
                _send_discord_alert(
                    f"🔁 **YRVI** IB Gateway still unreachable {mins} min in — the full "
                    f"restart didn't clear it (looks like the routine weekly token-expiry "
                    f"park). Cleared the saved auto-restart token and forced a fresh "
                    f"login{twofa}. Confirming recovery or paging in ~{COLD_RESTART_GRACE // 60} min…"
                )
            else:
                _watchdog_state["last_gateway_alert"] = now
                _send_discord_alert(
                    f"🚨 **YRVI** IB Gateway still unreachable {mins} min in — the full "
                    f"restart didn't recover it and the cold-restart escalation could not "
                    f"be sent (docker error).\n{_MANUAL_RESTART_HINT}"
                )
        elif (_watchdog_state["gateway_cold_restart_at"] is not None
                and _watchdog_state["last_gateway_alert"] is None
                and (now - _watchdog_state["gateway_cold_restart_at"]).total_seconds()
                    >= COLD_RESTART_GRACE):
            # Cold restart fired but still down past its grace window.
            _watchdog_state["last_gateway_alert"] = now
            twofa = (" — did you approve the IB Key 2FA push on your phone?"
                     if is_live else "")
            _send_discord_alert(
                f"🚨 **YRVI** IB Gateway still unreachable {mins} min in — the auto full "
                f"AND cold restarts did not recover it{twofa}. Manual intervention needed.\n"
                f"{_MANUAL_RESTART_HINT}"
            )
    else:
        if (_watchdog_state["gateway_down_since"] is not None
                and (_watchdog_state["last_gateway_alert"] is not None
                     or _watchdog_state["gateway_full_restart_at"] is not None
                     or _watchdog_state["gateway_cold_restart_at"] is not None)):
            down_sec = (now - _watchdog_state["gateway_down_since"]).total_seconds()
            # Healed by an auto restart = we fired one (full or cold) and never had to page.
            healed = ((_watchdog_state["gateway_full_restart_at"] is not None
                       or _watchdog_state["gateway_cold_restart_at"] is not None)
                      and _watchdog_state["last_gateway_alert"] is None)
            which = ("cold" if _watchdog_state["gateway_cold_restart_at"] is not None
                     else "full")
            _send_discord_alert(
                f"✅ **YRVI** IB Gateway port is reachable again "
                f"(was down {int(down_sec / 60)} min"
                f"{f' — auto {which}-restart recovered it' if healed else ''})."
            )
        _watchdog_state["gateway_down_since"]      = None
        _watchdog_state["last_gateway_alert"]      = None
        _watchdog_state["gateway_full_restart_at"] = None
        _watchdog_state["gateway_cold_restart_at"] = None
        _watchdog_state["gateway_restart_window_note_at"] = None

    # ── IBKR API connection (only when gateway port is up) ────────
    # Port open but ib_insync failing → gateway logged in but API broken (Scenario 3)
    # or stuck on an unexpected dialog that kept the port open (Scenario 2 edge case).
    if gw_up:
        ibkr = _probe_ibkr_bounded(settings)
        if not ibkr["connected"]:
            if _watchdog_state["ibkr_down_since"] is None:
                _watchdog_state["ibkr_down_since"] = now
            down_sec = (now - _watchdog_state["ibkr_down_since"]).total_seconds()
            err = ibkr.get("error") or "unknown error"
            soft_at = _watchdog_state["ibkr_soft_restart_at"]

            # "Port open but handshake dead" is the wedge signature — a hung API
            # listener that an IBC soft restart clears by relaunching the gateway
            # process (no 2FA, no container bounce). So self-heal FIRST and only
            # page a human if that fails. State machine, all gated on a persistent
            # outage (>= ALERT_THRESHOLD) and firing each step once per outage:
            #   0. in IBKR's OWN nightly server reset AND still inside
            #      IBKR_RESET_PATIENCE → hold off self-heal and stay SILENT. The
            #      outage is upstream, no restart can clear it, and on live every
            #      escalation costs an unattended IB Key push. Checked FIRST because
            #      it is the one cause where acting is strictly worse than waiting.
            #      Like step 1 it must NOT set last_ibkr_alert.
            #   1. still excusable as our own scheduled restart (in the window, inside
            #      AUTO_RESTART_PATIENCE, and IBC's command server still answering) →
            #      hold off self-heal (the gateway is genuinely cycling) and post ONE
            #      informational notice. This must NOT set last_ibkr_alert: that key
            #      gates the whole block below and is only cleared on recovery or a
            #      port-down, so latching it here disarmed self-heal for the entire
            #      episode and turned a failed nightly restart into a multi-day
            #      outage (see AUTO_RESTART_PATIENCE). Past the patience bound we
            #      fall through and treat it as the real fault it is.
            #   2. first response → send a soft restart. If the command server
            #      accepts it, note the time and wait. If it doesn't (older image
            #      without the command server), page a human immediately.
            #   3. soft restart didn't recover within the grace window → escalate.
            if down_sec >= alert_threshold and _watchdog_state["last_ibkr_alert"] is None:
                if _in_ibkr_reset_window(now) and down_sec < IBKR_RESET_PATIENCE:
                    if _watchdog_state["ibkr_reset_hold_at"] is None:
                        _watchdog_state["ibkr_reset_hold_at"] = now
                    print(f"[api/watchdog] IBKR API down {int(down_sec / 60)} min inside "
                          f"IBKR's nightly server reset (`{err}`) — holding off self-heal "
                          f"and staying silent (bound {IBKR_RESET_PATIENCE // 60} min)")
                elif _restart_window_excuse_holds(now, down_sec):
                    if _watchdog_state["ibkr_restart_window_note_at"] is None:
                        _watchdog_state["ibkr_restart_window_note_at"] = now
                        _send_discord_alert(
                            f"🔄 **YRVI** IB Gateway port is open but the IBKR API handshake "
                            f"failed for {int(down_sec / 60)} min (`{err}`). The scheduled "
                            f"daily restart is in progress, so auto-recovery is holding off "
                            f"briefly. If it isn't back within "
                            f"{AUTO_RESTART_PATIENCE // 60} min the watchdog will self-heal "
                            f"and report what it did — no action needed yet."
                        )
                elif soft_at is None:
                    # If we held off above and it still got here, the outage has
                    # outlasted IBKR's reset window — say so, or the operator reads a
                    # bare "unreachable for 30 min" with no hint why we waited.
                    held = ("This began during IBKR's nightly server reset and has now "
                            "outlasted it, so it is being treated as a real fault. "
                            if _watchdog_state["ibkr_reset_hold_at"] else "")
                    soft_ok, soft_why = _soft_restart_ibgateway()
                    if soft_ok:
                        _watchdog_state["ibkr_soft_restart_at"] = now
                        _send_discord_alert(
                            f"🔄 **YRVI** IBKR API unreachable for {int(down_sec / 60)} min "
                            f"(`{err}`). {held}Auto-recovery: sent an IB Gateway soft restart "
                            f"(reuses the session — no login, no 2FA). Confirming recovery "
                            f"or escalating in ~{SOFT_RESTART_GRACE // 60} min…"
                        )
                    else:
                        # No soft path available — escalate straight to a full
                        # `docker restart` (the api container does this via docker.sock),
                        # gated by the cross-episode cooldown lockout guard.
                        #
                        # soft_why == "hung" means IBC's command server stopped answering
                        # too. It lives in the gateway's JVM, so that is the whole process
                        # wedged, and NO soft restart could have worked — a full restart is
                        # the only thing that clears it, 2FA cost included on live.
                        is_live = port in _LIVE_IBKR_PORTS
                        why_str = {
                            "hung":   "IBC's command server stopped answering too — the "
                                      "gateway JVM is wedged, so only a full restart can clear it",
                            "absent": "IBC's command server is not enabled on this gateway image",
                            "rejected": "IBC's command server refused the RESTART "
                                        "(no OK reply; raw reply is in the api logs)",
                        }.get(soft_why, "the soft restart could not be sent")
                        if _full_restart_in_cooldown(now):
                            _watchdog_state["last_ibkr_alert"] = now
                            _send_discord_alert(
                                f"🚨 **YRVI** IB Gateway API failing {int(down_sec / 60)} min in — "
                                f"{why_str}, and a "
                                f"full-restart escalation is suppressed (one fired < "
                                f"{FULL_RESTART_COOLDOWN // 60} min ago — lockout guard).\n"
                                f"{_MANUAL_RESTART_HINT}"
                            )
                        elif _full_restart_ibgateway():
                            # Mark BOTH soft and full as fired so the state machine's
                            # next pass advances to the full-restart grace-wait branch
                            # (it dispatches on soft_at) instead of re-entering the soft
                            # branch and paging once the cooldown kicks in.
                            _watchdog_state["ibkr_soft_restart_at"] = now
                            _watchdog_state["ibkr_full_restart_at"] = now
                            _watchdog_state["last_full_restart_at"] = now
                            twofa = ("; ⚠️ **LIVE re-login needs IB Key 2FA — check your phone**"
                                     if is_live else " (paper — no 2FA)")
                            _send_discord_alert(
                                f"🔄 **YRVI** IBKR API unreachable for {int(down_sec / 60)} min "
                                f"(`{err}`); the soft restart was not accepted (no OK reply from "
                                f"IBC's command server), so escalated straight to a full gateway "
                                f"restart that re-runs login{twofa}. Confirming recovery or escalating in "
                                f"~{FULL_RESTART_GRACE // 60} min…"
                            )
                        else:
                            _watchdog_state["last_ibkr_alert"] = now
                            _send_discord_alert(
                                f"🚨 **YRVI** IB Gateway port is open but IBKR API connection failed "
                                f"for {int(down_sec / 60)} min. Error: `{err}`. Auto soft-restart "
                                f"not accepted (no OK reply from IBC's command server) and the full-restart "
                                f"escalation could not be sent (docker error).\n"
                                f"{_MANUAL_RESTART_HINT}"
                            )
                elif (_watchdog_state["ibkr_full_restart_at"] is None
                        and (now - soft_at).total_seconds() >= SOFT_RESTART_GRACE):
                    # Soft restart (session reuse) didn't clear it within grace →
                    # escalate to ONE full restart (re-runs login; live = 2FA),
                    # gated by the cross-episode cooldown (lockout guard).
                    is_live = port in _LIVE_IBKR_PORTS
                    if _full_restart_in_cooldown(now):
                        _watchdog_state["last_ibkr_alert"] = now
                        _send_discord_alert(
                            f"🚨 **YRVI** IB Gateway API still failing {int(down_sec / 60)} min in — "
                            f"the soft restart did not recover it (`{err}`) and a full-restart "
                            f"escalation is suppressed (one fired < {FULL_RESTART_COOLDOWN // 60} min "
                            f"ago — lockout guard).\n{_MANUAL_RESTART_HINT}"
                        )
                    elif _full_restart_ibgateway():
                        _watchdog_state["ibkr_full_restart_at"] = now
                        _watchdog_state["last_full_restart_at"] = now
                        twofa = ("; ⚠️ **LIVE re-login needs IB Key 2FA — check your phone**"
                                 if is_live else " (paper — no 2FA)")
                        _send_discord_alert(
                            f"🔄 **YRVI** IBKR API still failing {int(down_sec / 60)} min in — the "
                            f"soft restart didn't clear it, so escalated to a full gateway restart "
                            f"that re-runs login{twofa}. Confirming recovery or escalating in "
                            f"~{FULL_RESTART_GRACE // 60} min…"
                        )
                    else:
                        _watchdog_state["last_ibkr_alert"] = now
                        _send_discord_alert(
                            f"🚨 **YRVI** IB Gateway API still failing {int(down_sec / 60)} min in — "
                            f"the soft restart did not recover it (`{err}`) and the full-restart "
                            f"escalation could not be sent (docker error).\n{_MANUAL_RESTART_HINT}"
                        )
                elif (_watchdog_state["ibkr_full_restart_at"] is not None
                        and _watchdog_state["ibkr_cold_restart_at"] is None
                        and (now - _watchdog_state["ibkr_full_restart_at"]).total_seconds()
                            >= FULL_RESTART_GRACE):
                    # Full restart didn't clear it. The signature fix for the routine
                    # weekly token-expiry park is a COLD restart: the plain full restart
                    # just re-restored the expired session token and re-parked on the
                    # login dialog, so clear the saved token and force a fresh login.
                    # One-shot per episode (not cooldown-gated): it's a single login
                    # attempt, and it only fires after the full restart already failed.
                    is_live = port in _LIVE_IBKR_PORTS
                    if _cold_restart_ibgateway():
                        _watchdog_state["ibkr_cold_restart_at"] = now
                        _watchdog_state["last_full_restart_at"] = now
                        twofa = ("; ⚠️ **LIVE re-login needs IB Key 2FA — check your phone**"
                                 if is_live else " (paper — no 2FA)")
                        _send_discord_alert(
                            f"🔁 **YRVI** IBKR API still failing {int(down_sec / 60)} min in — the "
                            f"full restart didn't clear it (looks like the routine weekly "
                            f"token-expiry park). Cleared the saved auto-restart token and forced "
                            f"a fresh login{twofa}. Confirming recovery or paging in "
                            f"~{COLD_RESTART_GRACE // 60} min…"
                        )
                    else:
                        _watchdog_state["last_ibkr_alert"] = now
                        _send_discord_alert(
                            f"🚨 **YRVI** IB Gateway API still failing {int(down_sec / 60)} min in — "
                            f"the soft and full auto-restarts didn't recover it and the cold-restart "
                            f"escalation could not be sent (docker error).\n{_MANUAL_RESTART_HINT}"
                        )
                elif (_watchdog_state["ibkr_cold_restart_at"] is not None
                        and (now - _watchdog_state["ibkr_cold_restart_at"]).total_seconds()
                            >= COLD_RESTART_GRACE):
                    _watchdog_state["last_ibkr_alert"] = now
                    twofa = (" — did you approve the IB Key 2FA push on your phone?"
                             if port in _LIVE_IBKR_PORTS else "")
                    _send_discord_alert(
                        f"🚨 **YRVI** IB Gateway API still failing {int(down_sec / 60)} min in — "
                        f"soft, full, AND cold auto-restarts all failed to recover it (`{err}`){twofa}. "
                        f"Manual intervention needed.\n{_MANUAL_RESTART_HINT}"
                    )
        else:
            if (_watchdog_state["ibkr_down_since"] is not None
                    and (_watchdog_state["last_ibkr_alert"] is not None
                         or _watchdog_state["ibkr_soft_restart_at"] is not None
                         or _watchdog_state["ibkr_full_restart_at"] is not None
                         or _watchdog_state["ibkr_cold_restart_at"] is not None)):
                down_sec = (now - _watchdog_state["ibkr_down_since"]).total_seconds()
                # Healed by an auto-restart = we fired one (soft/full/cold) and never paged.
                healed = ((_watchdog_state["ibkr_soft_restart_at"] is not None
                           or _watchdog_state["ibkr_full_restart_at"] is not None
                           or _watchdog_state["ibkr_cold_restart_at"] is not None)
                          and _watchdog_state["last_ibkr_alert"] is None)
                which = ("cold" if _watchdog_state["ibkr_cold_restart_at"] is not None
                         else "full" if _watchdog_state["ibkr_full_restart_at"] is not None
                         else "soft")
                _send_discord_alert(
                    f"✅ **YRVI** IBKR API connection restored "
                    f"(was failing for {int(down_sec / 60)} min"
                    f"{f' — auto {which}-restart recovered it' if healed else ''})."
                )
            _watchdog_state["ibkr_down_since"] = None
            _watchdog_state["last_ibkr_alert"] = None
            _watchdog_state["ibkr_soft_restart_at"] = None
            _watchdog_state["ibkr_full_restart_at"] = None
            _watchdog_state["ibkr_cold_restart_at"] = None
            _watchdog_state["ibkr_restart_window_note_at"] = None
            _watchdog_state["ibkr_reset_hold_at"] = None
    else:
        # Gateway port is down — clear IBKR state; its episode timer resets when port returns
        _watchdog_state["ibkr_down_since"] = None
        _watchdog_state["last_ibkr_alert"] = None
        _watchdog_state["ibkr_soft_restart_at"] = None
        _watchdog_state["ibkr_full_restart_at"] = None
        _watchdog_state["ibkr_cold_restart_at"] = None
        _watchdog_state["ibkr_restart_window_note_at"] = None
        _watchdog_state["ibkr_reset_hold_at"] = None

    # ── Scheduler heartbeat ───────────────────────────────────────
    sched_ok = _scheduler_pid() is not None
    if not sched_ok:
        if _watchdog_state["scheduler_down_since"] is None:
            _watchdog_state["scheduler_down_since"] = now
        down_sec = (now - _watchdog_state["scheduler_down_since"]).total_seconds()
        if (down_sec >= alert_threshold
                and _watchdog_state["last_scheduler_alert"] is None):
            _watchdog_state["last_scheduler_alert"] = now
            _send_discord_alert(
                f"🚨 **YRVI** Scheduler heartbeat stale for {int(down_sec / 60)} min.\n"
                f"🔴 Manual restart required: "
                f"`{_compose_hint('restart', 'scheduler')}`"
            )
    else:
        if _watchdog_state["scheduler_down_since"] is not None:
            down_sec = (now - _watchdog_state["scheduler_down_since"]).total_seconds()
            _send_discord_alert(
                f"✅ **YRVI** Scheduler heartbeat resumed "
                f"(was stale for {int(down_sec / 60)} min)."
            )
        _watchdog_state["scheduler_down_since"] = None
        _watchdog_state["last_scheduler_alert"] = None


def _run_watchdog() -> None:
    """Background daemon thread: poll gateway + scheduler health every 5 minutes,
    every minute inside the Monday execution window."""
    time.sleep(90)  # let containers finish starting before the first check
    _write_watchdog_heartbeat()  # seed a baseline so the dead-man's switch starts fresh
    while True:
        try:
            _watchdog_check()
            # Only reached if the check completed without raising or hanging — so a
            # frozen or crash-looping watchdog stops updating this and the scheduler's
            # dead-man's switch fires.
            _write_watchdog_heartbeat()
            interval, _ = _watchdog_cadence(datetime.now(PST))
        except Exception as e:
            print(f"[api/watchdog] Unhandled error: {e}")
            interval = WATCHDOG_INTERVAL
        time.sleep(interval)


_WATCHDOG_SELF_HEAL_STALE_MIN = 20  # a bit past the scheduler's 15-min dead-man's-switch
                                     # threshold, so its page fires first and this is the
                                     # backstop.
# Inside the execution window that ordering is wrong: a 20-minute wait to recover the
# watchdog is longer than the run itself survives, and paging before acting just means
# the operator reads about a run that is already lost. In the window, act first.
# A healthy cycle there writes a heartbeat about every 70s (bounded probe + 60s sleep),
# so 5 minutes is ~4 missed cycles — far too many to be a slow box, fast enough to
# still matter to the run.
_WATCHDOG_SELF_HEAL_STALE_MIN_EXEC = 5


def _run_watchdog_selfheal_monitor() -> None:
    """Second daemon thread: if the watchdog heartbeat goes stale, restart this process.

    2026-08-04: the watchdog thread went silent for 15+ hours — no exception was ever
    logged, so it either died on something not caught by `except Exception` (e.g. a
    BaseException like asyncio.CancelledError) or hung forever inside a blocking call.
    Either way, nothing inside the same dead thread can recover it. The scheduler's
    dead-man's switch (check_api_watchdog_heartbeat) already detects this and pages
    Discord, but only ever advises a manual reboot — it never acts. This closes that
    gap: `restart: unless-stopped` on the api service gives us a fresh process with
    fresh threads, so exiting here is the actual fix, not just the alert.
    """
    time.sleep(600)  # let the watchdog get through several real cycles first
    while True:
        try:
            age_min = None
            if WATCHDOG_HEARTBEAT_FILE.exists():
                ts = datetime.fromisoformat(
                    json.loads(WATCHDOG_HEARTBEAT_FILE.read_text())["timestamp"])
                age_min = (datetime.now(PST) - ts).total_seconds() / 60
            stale_min = (_WATCHDOG_SELF_HEAL_STALE_MIN_EXEC
                         if _in_execution_window(datetime.now(PST))
                         else _WATCHDOG_SELF_HEAL_STALE_MIN)
            if age_min is None or age_min >= stale_min:
                print(f"[api/watchdog-selfheal] heartbeat "
                      f"{'missing' if age_min is None else f'stale {int(age_min)} min'} "
                      f"(threshold {stale_min} min) — "
                      f"restarting the api process to recover the watchdog thread")
                try:
                    _send_discord_alert(
                        "🔁 **YRVI** Gateway watchdog stopped checking in — "
                        "restarting the api process to recover it (self-heal, no action needed)."
                    )
                except Exception:
                    pass
                os._exit(1)  # let `restart: unless-stopped` do the recovery
        except Exception as e:
            print(f"[api/watchdog-selfheal] check failed: {e}")
        time.sleep(60 if _in_execution_window(datetime.now(PST)) else 120)


_LOG_RELEVANT_KEYWORDS = (
    "login", "failed", "failure", "error", "exception", "warn",
    "locked", "password", "connect", "disconnect", "starting", "started",
    "ready", "authenticated", "authentication", "2fa", "challenge",
    "exit", "crash", "timeout", "refused", "unrecognized", "autorestart",
)


def _write_gateway_status(status: str, event: str, lines: list) -> None:
    """Persist gateway login status + recent log lines to disk (survives API restarts)."""
    try:
        GATEWAY_STATUS_FILE.write_text(json.dumps({
            "status":       status,
            "last_event":   event,
            "updated":      datetime.now(PST).isoformat(),
            "recent_lines": lines[-8:],
        }))
    except Exception as e:
        print(f"[api/gateway-status] could not write status file: {e}")


def _read_gateway_status() -> dict:
    """Read the persisted gateway status file; returns empty dict on any error."""
    try:
        return json.loads(GATEWAY_STATUS_FILE.read_text())
    except Exception:
        return {}


# ── Weekly IB Key 2FA token tracking ───────────────────────────

def _last_weekly_token_reset(now: datetime) -> datetime:
    """Most recent Sunday 01:00 ET — when IBKR invalidates the weekly IB Key token."""
    et_now = now.astimezone(ET)
    days_since_sun = (et_now.weekday() - 6) % 7   # Mon=0 … Sun=6
    boundary = et_now.replace(hour=1, minute=0, second=0, microsecond=0) \
        - timedelta(days=days_since_sun)
    if boundary > et_now:          # early Sunday, before 1 AM → use last week's
        boundary -= timedelta(days=7)
    return boundary


def _next_weekly_token_reset(now: datetime) -> datetime:
    """Upcoming Sunday 01:00 ET — the next weekly token invalidation."""
    return _last_weekly_token_reset(now) + timedelta(days=7)


def _read_weekly_token() -> Optional[str]:
    """ISO timestamp of when the weekly token was established, or None."""
    try:
        ts = WEEKLY_TOKEN_FILE.read_text().strip()
        return ts or None
    except Exception:
        return None


def _set_weekly_token() -> None:
    """Record the token as established. Preserves a current-week timestamp
    across the week's daily auto-restarts, but overwrites a stale (pre-reset)
    one — otherwise a missed Sunday "autorestart file not found" line would
    freeze the displayed date at last week's value."""
    existing = _read_weekly_token()
    if existing:
        try:
            if (datetime.fromisoformat(existing).astimezone(ET)
                    >= _last_weekly_token_reset(datetime.now(PST))):
                return                     # already current this week — keep original time
        except Exception:
            pass                           # unparseable → fall through and rewrite
    try:
        WEEKLY_TOKEN_FILE.write_text(datetime.now(PST).isoformat())
        print("[api/weekly-token] token established — timestamp recorded")
    except Exception as e:
        print(f"[api/weekly-token] could not write token file: {e}")


def _clear_weekly_token() -> None:
    """Clear the established timestamp — 2FA is required again."""
    try:
        if WEEKLY_TOKEN_FILE.exists():
            WEEKLY_TOKEN_FILE.unlink()
            print("[api/weekly-token] token cleared — 2FA required")
    except Exception as e:
        print(f"[api/weekly-token] could not clear token file: {e}")


def _weekly_token_status() -> dict:
    """Computed weekly-token state for /api/status and the dashboard."""
    now         = datetime.now(PST)
    established  = _read_weekly_token()
    last_reset   = _last_weekly_token_reset(now)
    active = False
    if established:
        try:
            active = datetime.fromisoformat(established).astimezone(ET) >= last_reset
        except Exception:
            active = False
    return {
        # Only surface the timestamp while it's still valid for the current week.
        "weekly_token_established":     established if active else None,
        "weekly_token_active":          active,
        "weekly_token_next_reset":      _next_weekly_token_reset(now).isoformat(),
        # Enabled whenever this week's token isn't active yet (the last Sunday 1 AM
        # boundary is always in the past, so no separate time gate is needed).
        "weekly_token_refresh_enabled": not active,
    }


def _get_docker_container_state() -> dict:
    """
    Return Docker container info for ib_gateway.
    Keys: state (running|exited|restarting|not_found|unknown), exit_code
    Only meaningful when CONTAINERIZED=True.
    """
    if not CONTAINERIZED:
        return {"state": "unknown", "exit_code": None}
    try:
        import docker as docker_sdk
        client = docker_sdk.from_env()
        container = client.containers.get("ib_gateway")
        container.reload()
        s = container.attrs.get("State", {})
        return {
            "state":     s.get("Status", "unknown"),  # running/exited/restarting/paused/dead
            "exit_code": s.get("ExitCode"),
        }
    except Exception as e:
        err = str(e).lower()
        if "404" in err or "no such container" in err or "not found" in err:
            return {"state": "not_found", "exit_code": None}
        return {"state": "unknown", "exit_code": None}


def _fetch_recent_gateway_logs(tail: int = 15) -> list:
    """
    Pull the last `tail` lines directly from the ib_gateway container.
    Returns [] on any error (container stopped, Docker unavailable, etc.).
    """
    if not CONTAINERIZED:
        return []
    try:
        import docker as docker_sdk
        client    = docker_sdk.from_env()
        container = client.containers.get("ib_gateway")
        raw       = container.logs(tail=tail).decode("utf-8", errors="replace")
        return [l for l in raw.splitlines() if l.strip()][-tail:]
    except Exception:
        return []


def _get_gateway_detail(port: int) -> dict:
    """
    Aggregate all available gateway diagnostic info.
    Reads persisted file first, falls back to in-memory globals.
    """
    persisted  = _read_gateway_status()
    login_st   = persisted.get("status") or _gateway_login_status
    last_event = persisted.get("last_event") or _gateway_last_event
    lines      = persisted.get("recent_lines") or list(_gateway_recent_lines)
    docker_st  = _get_docker_container_state()
    return {
        "login_status":    login_st,
        "last_event":      last_event,
        "recent_lines":    lines,
        "container_state": docker_st["state"],
        "exit_code":       docker_st["exit_code"],
    }


def _run_gateway_log_monitor() -> None:
    """Tail ib_gateway logs via Docker SDK and alert on login failures or lockouts."""
    global _gateway_login_status, _gateway_last_event, _gateway_recent_lines
    import docker as docker_sdk
    time.sleep(60)  # let the gateway container finish starting

    while True:
        _gateway_login_status = "unknown"
        terminal = False
        container = None
        started_at = ""
        _recent: list = []   # relevant lines collected this session

        def _add_line(line: str) -> None:
            """Buffer a relevant log line (keep last 20)."""
            ll = line.lower()
            if any(kw in ll for kw in _LOG_RELEVANT_KEYWORDS):
                _recent.append(line[:200])   # cap line length
                if len(_recent) > 20:
                    _recent.pop(0)
                _gateway_recent_lines[:] = _recent

        def _set_status(status: str, event: str) -> None:
            global _gateway_login_status, _gateway_last_event
            _gateway_login_status = status
            _gateway_last_event   = event
            _write_gateway_status(status, event, _recent)

        try:
            client = docker_sdk.from_env()
            container = client.containers.get("ib_gateway")
            container.reload()
            started_at = container.attrs["State"]["StartedAt"]

            login_attempts = 0
            # IBC logs "Login attempt: N" for its own automatic re-logins too —
            # after an unanswered IB Key push, and after IBKR's "too many failed
            # login attempts, wait 55 seconds" throttle. Those are not password
            # failures, so they don't count toward the repeated-failure check.
            # On 2026-10-02 (live) four timed-out pushes latched "failed" at
            # attempt 4, and the badge stayed red after the login completed.
            auto_relogin = False
            repeat_alerted = False

            # The stream opens with tail=100, so the first lines are replayed
            # history. Alerting on those would re-page for a 2FA push that was
            # answered hours ago every time this monitor reconnects. Backlog is
            # delivered as fast as the socket allows, so a short warmup cleanly
            # separates it from live lines.
            stream_started = time.monotonic()

            for chunk in container.logs(stream=True, follow=True, tail=100):
                line = chunk.decode("utf-8").strip()
                ll = line.lower()
                _add_line(line)
                is_backlog = (time.monotonic() - stream_started) < 3.0

                # Weekly IB Key 2FA token state (IBC logs one of these on every restart).
                if "autorestart file not found" in ll:
                    _clear_weekly_token()          # token reset → 2FA required this boot
                elif "autorestart file found" in ll and "will not be required" in ll:
                    _set_weekly_token()            # token active → no 2FA needed

                if "locked out" in ll:
                    _set_status("locked", line)
                    _send_discord_alert(
                        "🔒 IBKR account locked out — too many failed login attempts. "
                        "Stop the gateway and reset your password."
                    )
                    terminal = True
                    break

                if ("login failed" in ll or "authentication failed" in ll
                        or "unrecognized username or password" in ll):
                    _set_status("failed", line)
                    _send_discord_alert(
                        "❌ IB Gateway login failed — check your IBKR credentials."
                    )
                    terminal = True
                    break

                if ("re-login after second factor authentication timeout" in ll
                        or "too many failed login attempts" in ll):
                    auto_relogin = True

                # "login attempt:" with the colon — IBKR's throttle line says
                # "too many failed login attempts" and must not count as one.
                if "login attempt:" in ll:
                    if auto_relogin:
                        auto_relogin = False
                    else:
                        login_attempts += 1
                    # Not terminal: keep tailing so a later "Login has completed"
                    # can still set the status back to ok.
                    if login_attempts > 3 and not repeat_alerted:
                        repeat_alerted = True
                        _set_status("failed", line)
                        _send_discord_alert(
                            "⚠️ IB Gateway repeated login failures — possible wrong password."
                        )

                # ── The IB Key push: the only moment tapping the phone helps ──
                # Deliberately NOT gated by _in_auto_restart_window(). The daily
                # restart is 11:59 PM and the 2026-07-17 push landed at 10:35 PM —
                # close enough that window-softening would have buried the one
                # alert that was actually actionable. The pre-existing watchdog
                # alerts fire when a *restart* is attempted, which on 2026-07-17
                # was 72 minutes before IBKR issued the challenge: by the time the
                # push existed, the alerting had gone quiet. This is the event that
                # matters, so it always pages at full volume.
                if not is_backlog and "second factor authentication initiated" in ll:
                    _send_discord_alert(
                        "🚨 **YRVI** IB Gateway is waiting on an **IB Key 2FA "
                        "approval — tap your phone NOW**. IBKR's window is short "
                        "(~14 min observed). An unanswered push leaves the gateway "
                        "parked on the login screen with trading DOWN."
                    )

                # The push expired. IBC logs this and then goes silent, so it is
                # the last signal before what is otherwise an invisible outage —
                # on 2026-07-17 this line was followed by 26 hours of nothing.
                # Wording splits on IBC's own verdict so it stays accurate both
                # before and after the v5.2.70 relogin fix is deployed.
                if not is_backlog and "re-login after second factor authentication timeout" in ll:
                    if "not required" in ll:
                        _send_discord_alert(
                            "🚨 **YRVI** IB Key 2FA push went **UNANSWERED** and the "
                            "gateway is parked on the login screen — it will NOT retry "
                            "on its own. Trading is DOWN until it is restarted.\n"
                            "🔧 **Fix:** dashboard → **Help** → **Restart Gateway**, "
                            "then approve the IB Key push within a few minutes."
                        )
                    else:
                        _send_discord_alert(
                            "⚠️ **YRVI** IB Key 2FA push went unanswered — IB Gateway "
                            "is retrying the login by itself. Watch your phone for a "
                            "fresh push; a ✅ recovery message follows once it is back."
                        )

                if "login has completed" in ll or "logged in" in ll:
                    login_attempts = 0
                    repeat_alerted = False
                    _set_status("ok", line)
                    # A successful login confirms the token is established. After a
                    # 2FA approval the "autorestart file found" line only appears on
                    # the next restart, so this is the timely establishment signal.
                    # No-op if already recorded earlier this week.
                    _set_weekly_token()

        except Exception as e:
            print(f"[api/gateway-log-monitor] error: {e}")

        if terminal:
            # Hold the terminal status until the container is actually restarted.
            print(f"[api/gateway-log-monitor] terminal state ({_gateway_login_status}), "
                  "pausing until container restarts")
            while True:
                time.sleep(60)
                try:
                    container.reload()
                    new_started_at = container.attrs["State"]["StartedAt"]
                    if new_started_at != started_at:
                        print("[api/gateway-log-monitor] container restarted, resuming")
                        break
                except Exception:
                    pass
        else:
            time.sleep(15)  # brief pause before reconnecting after a non-terminal exit


# One-time migration marker: presence means the v5.2.89 stop-loss-default migration
# has already run on this box, so it never runs (or re-notifies) again — a user who
# later turns the stop loss back off stays off.
STOP_LOSS_MIGRATION_MARKER = (
    Path("/data/migration_stop_loss_default_applied") if CONTAINERIZED
    else BASE_DIR / "migration_stop_loss_default_applied"
)


def _apply_stop_loss_default_migration() -> None:
    """One-time: enable Stop Loss on Wheel Holdings for existing boxes (v5.2.89).

    v5.2.89 made `wheel_stop_loss_enabled` default ON. Fresh installs get that from
    settings_default.json, but every already-installed box materialized the FULL
    default file into settings.json at install time (entrypoint `initialize_settings`),
    so it carries an explicit `false` the new default can't override. This flips that
    explicit `false` to `true` ONCE and tells the operator, so a box already running
    adopts the team's new default without a manual toggle.

    Only an explicit `false` is touched — a box that already has it on, or has the key
    absent (which the new default covers), is left alone and not notified. Runs exactly
    once (marker file); after that a user turning it back off is never overridden.
    """
    if STOP_LOSS_MIGRATION_MARKER.exists():
        return
    try:
        if not SETTINGS_FILE.exists():
            STOP_LOSS_MIGRATION_MARKER.touch()   # nothing to migrate (default seeds it ON)
            return
        raw = json.loads(SETTINGS_FILE.read_text())
        if raw.get("wheel_stop_loss_enabled") is False:
            raw["wheel_stop_loss_enabled"] = True
            save_settings(raw)
            pct = int(float(raw.get("stop_loss_pct", 0.10)) * 100)
            _send_discord_alert(
                f"🛡️ **YRVI** Stop Loss on Wheel Holdings is now **ON by default** — a "
                f"holding is sold at the weekly Monday check if it falls more than {pct}% "
                f"below its assigned strike. The You Rock team adopted this as the more "
                f"conservative default, so it was enabled on your box.\n"
                f"Prefer the old behavior (exit only on call-away or a screener drop)? "
                f"Turn it off under **Settings → Stop Loss on Wheel Holdings**."
            )
            print("[api/migration] stop-loss default: enabled (was explicitly off)")
        else:
            print("[api/migration] stop-loss default: no change needed")
        STOP_LOSS_MIGRATION_MARKER.touch()
    except Exception as e:
        # Don't write the marker — retry on the next start rather than silently skip.
        print(f"[api/migration] stop-loss default migration failed (retries next start): {e}")


CSP_M_VIX_MIGRATION_MARKER = (
    Path("/data/migration_csp_m_vix_applied") if CONTAINERIZED
    else BASE_DIR / "migration_csp_m_vix_applied"
)


def _apply_csp_m_vix_migration() -> None:
    """One-time: turn the VIX stress rule on for boxes already on YRVI-CSP-M (v5.2.139).

    v5.2.139 made `vix_stress_enabled` part of the YRVI-CSP-M track. A box that was
    on CSP-M before the update has it off (default), so without this it would show
    Custom. Only a box running csp_only_mode + monthly is touched; every other box
    is a silent no-op. Marker-gated, so a user who turns it back off stays off.
    """
    if CSP_M_VIX_MIGRATION_MARKER.exists():
        return
    try:
        raw = json.loads(SETTINGS_FILE.read_text()) if SETTINGS_FILE.exists() else {}
        if (raw.get("csp_only_mode") is True and raw.get("option_tenor") == "monthly"
                and raw.get("vix_stress_enabled") is not True):
            raw["vix_stress_enabled"] = True
            save_settings(raw)
            level = float(raw.get("vix_stress_level", 20))
            delta = float(raw.get("vix_stress_delta", 0.10))
            _send_discord_alert(
                f"🌡️ **YRVI-CSP-M** now includes the **VIX stress rule**, so it was turned on "
                f"for this box. When the VIX is above {level:g} at the Monday entry, new "
                f"monthly puts target {delta:.2f} delta instead of ~0.20. In the 2017–2026 "
                f"backtest it cut the worst drawdown from −25% to −17% at about the same "
                f"return.\nTo turn it off: **Settings → Strategy Track** (the badge then "
                f"shows Custom)."
            )
            print("[api/migration] CSP-M VIX rule: enabled")
        else:
            print("[api/migration] CSP-M VIX rule: no change needed")
        CSP_M_VIX_MIGRATION_MARKER.touch()
    except Exception as e:
        print(f"[api/migration] CSP-M VIX migration failed (retries next start): {e}")


# Last Flex NAV backfill (in memory; the dashboard shows it). One automatic run
# per ET day — IBKR publishes a day's NAV overnight, so it also heals any day
# the box was down for.
_nav_backfill_status: dict = {"last_run": None, "last_day": None, "result": None}


def _nav_backfill() -> dict:
    """Fill missing days of the account-value chart from IBKR Flex daily NAV.
    Needs flex_nav_token (or flex_token) + flex_nav_query_id (a separate query from the trades one
    the Reconciler uses, so a year-long period can never touch ytd_tracker)."""
    # A login with both a live and a paper account has a Flex token per account,
    # and a token only runs queries built under its own account. flex_token
    # serves the Reconciler's trades query (often the live one), so the NAV query
    # can bring its own token; empty = share flex_token.
    token    = (_read_secret_or_env("flex_nav_token",   "IBKR_FLEX_NAV_TOKEN")
                or _read_secret_or_env("flex_token",    "IBKR_FLEX_TOKEN"))
    query_id = _read_secret_or_env("flex_nav_query_id", "IBKR_FLEX_NAV_QUERY_ID")
    if not token or not query_id:
        result = {"status": "not_configured"}
    else:
        try:
            from reconciler import _fetch_flex_xml
            try:
                parsed = nav_history.parse_flex_nav(_fetch_flex_xml(token, query_id))
            except nav_history.FlexNavNoDates:
                parsed = None
                result = {"status": "no_nav_dates",
                          "detail": "The Flex query's NAV rows have no dates — edit the "
                                    "query and tick 'Report Date' (or Select All) in the "
                                    "'Net Asset Value (NAV) in Base' section."}
            if parsed is None:
                pass
            elif not parsed:
                result = {"status": "no_nav_rows",
                          "detail": "The Flex query returned no daily NAV — add the "
                                    "'Net Asset Value (NAV) in Base' section to it."}
            else:
                added = {acct: nav_history.backfill(acct, days) for acct, days in parsed.items()}
                result = {"status": "ok", "added": added,
                          "days_in_report": {a: len(d) for a, d in parsed.items()}}
        except Exception as e:
            result = {"status": "error", "detail": str(e)}
    print(f"[api] nav backfill: {result}")
    _nav_backfill_status.update(
        last_run=datetime.now(ET).isoformat(timespec="seconds"),
        last_day=datetime.now(ET).date().isoformat(), result=result)
    return result


def _run_nav_recorder() -> None:
    """Read Net Liq every 5 minutes during market hours so the Dashboard's
    account-value chart fills in even when nobody has the dashboard open (the
    read itself records — see _fetch_ibkr_data). Uses the same 30s-cached
    snapshot as every endpoint, so an open dashboard adds no extra fetches.
    Stays off the gateway while trading is paused (paused = gateway down)."""
    time.sleep(60)  # let the gateway settle after an api start
    while True:
        try:
            if not _trading_paused() and nav_history.market_open_now():
                _get_ibkr_data(load_settings())
            nav_history.flush()
            # Once a day (and once at start): fill gaps from IBKR Flex. A failed
            # run (IBKR's "try again shortly", a network blip) retries after 30 min
            # rather than waiting for tomorrow.
            if _nav_backfill_status["last_day"] != datetime.now(ET).date().isoformat():
                _nav_backfill()
            elif ((_nav_backfill_status.get("result") or {}).get("status") == "error"
                  and _nav_backfill_status.get("last_run")
                  and datetime.now(ET) - datetime.fromisoformat(_nav_backfill_status["last_run"])
                      >= timedelta(minutes=30)):
                _nav_backfill()
        except Exception as e:
            print(f"[api] nav recorder: {e}")
        time.sleep(nav_history.INTRADAY_STEP_SEC)


@app.on_event("startup")
async def _startup() -> None:
    # One-time settings migrations (marker-gated); off the event loop so a first-boot
    # Discord post never delays readiness.
    threading.Thread(target=_apply_stop_loss_default_migration, daemon=True,
                     name="yrvi-migration-stoploss").start()
    threading.Thread(target=_apply_csp_m_vix_migration, daemon=True,
                     name="yrvi-migration-csp-m-vix").start()
    t = threading.Thread(target=_run_watchdog, daemon=True, name="yrvi-watchdog")
    t.start()
    print("[api] Health watchdog started")
    threading.Thread(target=_run_watchdog_selfheal_monitor, daemon=True,
                     name="yrvi-watchdog-selfheal").start()
    print("[api] Watchdog self-heal monitor started")
    threading.Thread(target=_run_nav_recorder, daemon=True,
                     name="yrvi-nav-recorder").start()
    if CONTAINERIZED:
        t2 = threading.Thread(target=_run_gateway_log_monitor, daemon=True, name="yrvi-gateway-log-monitor")
        t2.start()
        print("[api] Gateway log monitor started")


@app.post("/api/gateway/reset-installation")
def reset_gateway_installation():
    """
    Wipe the ib_gateway_settings volume and restart the container so IBC
    reinstalls the correct Gateway version from scratch.  Only needed when
    the Docker image updates to a new Gateway version that isn't in the volume
    (IBC exits with code 4: "Offline TWS/Gateway version X is not installed").
    Credentials (ibc_config.ini / .env) are host-mounted and are NOT affected.
    """
    if not CONTAINERIZED:
        raise HTTPException(status_code=400, detail="Reset is only available in containerized mode")
    try:
        import docker as docker_sdk
        client = docker_sdk.from_env()

        # ── 1. Locate the settings volume from the container's mount list ──
        try:
            container = client.containers.get("ib_gateway")
        except Exception:
            raise HTTPException(status_code=404, detail="ib_gateway container not found")

        settings_volume = None
        for mount in container.attrs.get("Mounts", []):
            if (mount.get("Type") == "volume"
                    and mount.get("Destination") == "/home/ibgateway/Jts"):
                settings_volume = mount.get("Name")
                break

        if not settings_volume:
            raise HTTPException(status_code=500,
                                detail="Could not locate ib_gateway_settings volume in container mounts")

        # ── 2. Stop the container ──────────────────────────────────────────
        try:
            container.stop(timeout=15)
        except Exception:
            pass   # already stopped — that's fine

        # ── 3. Remove the stopped container to release its volume reference ─
        # Docker won't remove a volume while any container (even stopped) still
        # references it, so we must remove the container first.
        try:
            container.remove(force=True)
        except Exception as e:
            raise HTTPException(status_code=500,
                                detail=f"Could not remove container: {e}")

        # ── 4. Remove the stale volume ────────────────────────────────────
        try:
            vol = client.volumes.get(settings_volume)
            vol.remove()
        except Exception as e:
            raise HTTPException(status_code=500,
                                detail=f"Could not remove volume {settings_volume}: {e}")

        # ── 5. Recreate container + fresh volume via docker compose ───────
        # container.start() won't work after remove(); docker compose up
        # recreates the container with the correct config and mounts, and
        # Docker auto-creates the named volume fresh on first mount.
        result = subprocess.run(
            _compose_argv("up", "-d", "ib_gateway"),
            cwd="/host_repo", capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            raise HTTPException(status_code=500,
                                detail=f"docker compose up failed: {result.stderr[:300]}")

        print(f"[api/reset-gateway] wiped {settings_volume} and recreated ib_gateway")
        return {"success": True,
                "message": "Gateway installation reset — IBC is reinstalling (~2 min). "
                           "Run diagnostics again once the gateway comes back up."}

    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/api/gateway/refresh-token")
def refresh_weekly_token():
    """
    Restart ib_gateway to trigger the weekly IB Key 2FA push notification.
    Used on Sunday (after the 1 AM ET token invalidation) so the user can get
    their phone prompt at a convenient time instead of waiting for the nightly
    auto-restart. The log monitor records the new token once login completes.
    """
    if not CONTAINERIZED:
        raise HTTPException(status_code=400, detail="Only available in containerized mode")
    try:
        _restart_ibgateway()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Gateway restart failed: {e}")
    return {"success": True,
            "message": "Gateway restarting — check your phone for the IB Key approval."}


@app.post("/api/gateway/restart")
def restart_gateway():
    """Operator-triggered full restart of the ib_gateway container — the one-click
    unwedge for the dashboard.

    This does the same `docker restart ib_gateway` the Discord pages used to ask the
    operator to run in a terminal, so a non-technical operator on any OS can recover
    a wedged gateway (port open but API handshake dead, or port refused) without a
    shell. A full restart re-runs IBC login: automatic on PAPER, an IB Key 2FA push
    on LIVE (the operator must approve it on their phone).

    A human deliberately clicking this is intentional, so it is NOT gated by the
    watchdog's auto-restart cooldown — but we record it as the last full restart so
    the watchdog's lockout guard won't immediately fire another on top of it.
    """
    if not CONTAINERIZED:
        raise HTTPException(status_code=400, detail="Only available in containerized mode")
    settings = load_settings()
    is_live = settings.get("ibkr_port", 4004) in _LIVE_IBKR_PORTS
    if not _full_restart_ibgateway():
        raise HTTPException(
            status_code=500,
            detail="Gateway restart AND compose recreate both failed — Docker itself may "
                   "be wedged. Relaunch YRVI from the dock icon, or reboot the machine. "
                   "(Details in the api container logs.)",
        )
    # Record the restart and clear in-flight outage flags so the watchdog evaluates
    # the freshly-restarted gateway cleanly on its next cycle instead of double-firing.
    now = datetime.now(PST)
    _watchdog_state["last_full_restart_at"] = now
    _watchdog_state["last_gateway_alert"]   = None
    _watchdog_state["last_ibkr_alert"]      = None
    _watchdog_state["ibkr_restart_window_note_at"]    = None
    _watchdog_state["gateway_restart_window_note_at"] = None
    print(f"[api/gateway-restart] operator-triggered full restart (live={is_live})")
    msg = ("Gateway restarting — re-running login. "
           + ("⚠️ LIVE: approve the IB Key 2FA push on your phone now. "
              if is_live else "Paper logs in automatically (no 2FA). ")
           + "Give it ~1–2 min, then re-run diagnostics to confirm it's back.")
    return {"success": True, "is_live": is_live, "message": msg}


@app.post("/api/gateway/unwedge")
def unwedge_gateway():
    """Soft-restart the gateway, falling back to a full restart — for the RUN to call.

    Distinct from /api/gateway/restart, which is the operator's one-click button and
    goes straight to a full restart (an IB Key 2FA push on live). An automated caller
    must try the soft path FIRST: it reuses the authenticated session, so it clears a
    wedged API listener with no login and no 2FA. Only if IBC's command server doesn't
    accept it do we spend a full restart.

    Exists because the scheduler container has no docker.sock — the api does — so the
    Monday run can't restart the gateway itself. Rather than sit through the watchdog's
    self-heal latency while the market runs out, the run posts here on the second failed
    connect and keeps retrying.

    Honors the same cross-episode cooldown as the watchdog so a retrying run and the
    watchdog can't stack restarts into an IBKR lockout.
    """
    if not CONTAINERIZED:
        raise HTTPException(status_code=400, detail="Only available in containerized mode")

    now = datetime.now(PST)
    soft_ok, soft_why = _soft_restart_ibgateway()
    if soft_ok:
        _watchdog_state["ibkr_soft_restart_at"] = now
        print("[api/unwedge] soft restart accepted (session reused — no 2FA)")
        return {"success": True, "method": "soft", "soft_result": soft_why,
                "message": "IBC soft restart accepted — gateway relaunching on the "
                           "existing session (no login, no 2FA)."}

    # soft_why == "hung" is the informative one: IBC's command server went silent
    # along with the API listener, so the JVM itself is wedged and no soft restart
    # was ever going to work. Say so, rather than reporting a mysterious refusal.
    why_str = {
        "hung":     "the gateway JVM is wedged (IBC's command server stopped answering too), "
                    "so a soft restart was impossible",
        "absent":   "IBC's command server is not enabled on this gateway image",
        "rejected": "IBC's command server refused the RESTART",
    }.get(soft_why, "the soft restart could not be sent")

    if _full_restart_in_cooldown(now):
        print(f"[api/unwedge] no soft path ({soft_why}); full restart suppressed by cooldown")
        return {"success": False, "method": "none", "soft_result": soft_why,
                "message": f"No soft path — {why_str} — and a full restart fired < "
                           f"{FULL_RESTART_COOLDOWN // 60} min ago (lockout guard)."}

    if not _full_restart_ibgateway():
        raise HTTPException(status_code=500,
                            detail=f"no soft path ({soft_why}); docker restart and compose "
                                   f"recreate both failed — Docker itself may be wedged")

    _watchdog_state["last_full_restart_at"]    = now
    _watchdog_state["gateway_full_restart_at"] = now
    is_live = load_settings().get("ibkr_port", 4004) in _LIVE_IBKR_PORTS
    print(f"[api/unwedge] escalated to full restart ({soft_why}, live={is_live})")
    return {"success": True, "method": "full", "soft_result": soft_why, "is_live": is_live,
            "message": f"Full restart done — {why_str}. "
                       + ("⚠️ LIVE: approve the IB Key 2FA push."
                          if is_live else "Paper logs in automatically.")}


@app.post("/api/restart-scheduler")
def restart_scheduler():
    if CONTAINERIZED:
        try:
            r = subprocess.run(
                ["docker", "restart", "yrvi-scheduler-1"],
                capture_output=True, text=True, timeout=30,
            )
        except FileNotFoundError:
            raise HTTPException(status_code=503, detail="docker CLI not installed in api container")
        except subprocess.TimeoutExpired:
            raise HTTPException(status_code=504, detail="docker restart timed out after 30s")
        if r.returncode != 0:
            msg = (r.stderr or r.stdout or "").strip() or "unknown docker error"
            raise HTTPException(status_code=500, detail=f"docker restart failed: {msg}")
        return {"success": True, "container": "yrvi-scheduler-1"}

    uid = os.getuid()
    service = "com.yourockfund.scheduler"
    errors: list[str] = []

    # 1. Try kickstart -k (kills running instance then relaunches)
    r = subprocess.run(
        ["launchctl", "kickstart", "-k", f"gui/{uid}/{service}"],
        capture_output=True, text=True, timeout=10,
    )
    print(f"[api] kickstart stdout: {r.stdout!r}  stderr: {r.stderr!r}  rc={r.returncode}")
    if r.returncode != 0:
        errors.append(f"kickstart rc={r.returncode}: {r.stderr.strip() or r.stdout.strip()}")

        # 2. Fallback: stop then start
        r2 = subprocess.run(["launchctl", "stop", service], capture_output=True, text=True, timeout=10)
        print(f"[api] stop rc={r2.returncode} stderr={r2.stderr!r}")
        time.sleep(1)
        r3 = subprocess.run(["launchctl", "start", service], capture_output=True, text=True, timeout=10)
        print(f"[api] start rc={r3.returncode} stderr={r3.stderr!r}")
        if r3.returncode != 0:
            errors.append(f"stop/start rc={r3.returncode}: {r3.stderr.strip() or r3.stdout.strip()}")

    time.sleep(2)
    pid = _scheduler_pid()
    if pid is None:
        detail = "Scheduler did not start. " + " | ".join(errors) if errors else "Scheduler did not start — check scheduler_log.txt"
        raise HTTPException(status_code=500, detail=detail)
    return {"success": True, "pid": pid, "errors": errors}


class ShutdownRequest(BaseModel):
    confirm: str

class ReconcileUploadRequest(BaseModel):
    xml: str
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    dry_run: bool = True

class ReconcileFlexRequest(BaseModel):
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    dry_run: bool = True

class YtdWeekRequest(BaseModel):
    week_start: str        # YYYY-MM-DD
    premium_collected: float

class ReconcileCommitRequest(BaseModel):
    weeks: list  # list of week dicts from a previous preview

class FeedbackRequest(BaseModel):
    type: str    # "bug" | "feature"
    message: str


# Option A — "Pause Trading": stop only the trading engine (gateway +
# scheduler). api + web + secrets stay up so the dashboard remains reachable
# and can resume trading from the browser.
TRADING_CONTAINERS = [
    "ib_gateway",
    "yrvi-scheduler-1",
]

# Option B — "Restart All": bounce every container. api is last so the HTTP
# response returns (and the other containers finish restarting) before this
# container restarts itself.
RESTART_ALL_CONTAINERS = [
    "yrvi-secrets-1",
    "ib_gateway",
    "yrvi-scheduler-1",
    "yrvi-web-1",
    "yrvi-api-1",
]

# Stop order: api is last so the HTTP response can return before this
# container kills itself.
SHUTDOWN_CONTAINERS = [
    "yrvi-scheduler-1",
    "yrvi-web-1",
    "ib_gateway",
    "yrvi-secrets-1",
    "yrvi-api-1",
]


@app.post("/api/shutdown")
def shutdown_stack(body: ShutdownRequest):
    if body.confirm != "shutdown":
        raise HTTPException(status_code=400, detail='Confirmation token required: send {"confirm":"shutdown"}')
    if not CONTAINERIZED:
        raise HTTPException(status_code=501, detail="Shutdown is only available in Docker mode")

    def do_shutdown():
        time.sleep(1)  # let the HTTP response flush before we start stopping containers
        for name in SHUTDOWN_CONTAINERS:
            try:
                subprocess.run(
                    ["docker", "stop", name],
                    capture_output=True, text=True, timeout=30,
                )
            except Exception:
                # best-effort — keep going so api (last) still gets stopped
                pass

    threading.Thread(target=do_shutdown, daemon=True).start()
    return {"success": True, "message": "Shutdown initiated"}


@app.post("/api/trading/stop")
def trading_stop():
    """Option A — Pause Trading: stop the IB Gateway + scheduler only.
    api/web/secrets keep running so the dashboard stays reachable and can
    resume from the browser. No confirmation token: fully reversible in-app."""
    if not CONTAINERIZED:
        raise HTTPException(status_code=501, detail="Only available in Docker mode")

    # Set the pause marker BEFORE stopping, so the watchdog never sees the
    # gateway drop as an outage (even if it polls mid-stop).
    try:
        TRADING_PAUSED_FILE.write_text(datetime.now(PST).isoformat())
    except Exception:
        pass

    stopped, failed = [], []
    for name in TRADING_CONTAINERS:
        try:
            r = subprocess.run(["docker", "stop", name],
                               capture_output=True, text=True, timeout=40)
            (stopped if r.returncode == 0 else failed).append(name)
        except Exception:
            failed.append(name)
    return {"success": not failed, "stopped": stopped, "failed": failed,
            "message": "Trading paused — Gateway and scheduler stopped"
                       if not failed else f"Some containers failed to stop: {failed}"}


@app.post("/api/trading/start")
def trading_start():
    """Resume trading — start the IB Gateway + scheduler back up.
    On live, the Gateway restart triggers an IB Key 2FA push."""
    if not CONTAINERIZED:
        raise HTTPException(status_code=501, detail="Only available in Docker mode")

    # Clear the pause marker so the watchdog resumes normal gateway/scheduler
    # supervision once they're back up.
    try:
        TRADING_PAUSED_FILE.unlink(missing_ok=True)
    except Exception:
        pass

    started, failed = [], []
    for name in TRADING_CONTAINERS:
        try:
            r = subprocess.run(["docker", "start", name],
                               capture_output=True, text=True, timeout=40)
            (started if r.returncode == 0 else failed).append(name)
        except Exception:
            failed.append(name)
    return {"success": not failed, "started": started, "failed": failed,
            "message": "Trading resumed — Gateway and scheduler starting"
                       if not failed else f"Some containers failed to start: {failed}"}


@app.post("/api/restart-all")
def restart_all():
    """Option B — Restart All: bounce every container (a clean reboot without
    a rebuild). api restarts itself last, so the response returns and the other
    containers finish restarting first; the dashboard reconnects in ~30–60s."""
    if not CONTAINERIZED:
        raise HTTPException(status_code=501, detail="Only available in Docker mode")

    def do_restart():
        time.sleep(1)  # let the HTTP response flush before we start bouncing
        for name in RESTART_ALL_CONTAINERS:
            try:
                subprocess.run(["docker", "restart", name],
                               capture_output=True, text=True, timeout=60)
            except Exception:
                # best-effort — keep going so api (last) still restarts
                pass

    threading.Thread(target=do_restart, daemon=True).start()
    return {"success": True, "message": "Restart initiated"}


_IBKR_EMPTY: dict = {
    "connected": False, "account_value": None, "buying_power": None,
    "settled_cash": None, "unrealized_pnl": None, "realized_pnl": None,
    "maintenance_margin": None, "excess_liquidity": None,
    "account": None, "account_summary": None, "portfolio": [], "error": None,
    "deployed": None,
}

# Qualified Stock contracts, keyed by symbol. Qualifying costs a round trip and
# a conId never changes, so cache it for the life of the process — otherwise the
# 30s poll re-qualifies the same five names all day long.
_stk_contract_cache: dict = {}


def _underlying_prices(ib, symbols: list) -> dict:
    """Live underlying price per symbol, so an option row can say what the stock
    is actually doing without opening a second app to look it up.

    Streaming first, last-daily-close as the fallback: on a closed market (or a
    symbol without a streaming entitlement) every tick field comes back nan, and
    that is NOT the same as "no price" — the daily bar is a different request
    path and usually still answers. Same shape as wheel_manager._get_stock_price.
    """
    from ib_insync import Stock
    out: dict = {}
    if not symbols:
        return out

    missing = [s for s in symbols if s not in _stk_contract_cache]
    if missing:
        try:
            for q in ib.qualifyContracts(*[Stock(s, "SMART", "USD") for s in missing]):
                _stk_contract_cache[q.symbol] = q
        except Exception as e:
            print(f"[api] underlying qualify failed: {e}")

    subs = []
    for sym in symbols:
        c = _stk_contract_cache.get(sym)
        if c is None:
            continue
        try:
            subs.append((sym, c, ib.reqMktData(c, snapshot=False)))
        except Exception as e:
            print(f"[api] underlying reqMktData failed for {sym}: {e}")
    if not subs:
        return out

    def _px(t):
        for v in (t.last, t.close, t.bid):
            if v is not None and v == v and v > 0:   # v == v filters nan
                return round(float(v), 2)
        return None

    # Poll instead of a flat sleep, and stop the moment every name has ticked —
    # same reasoning as the PnLSingle loop below: a fixed wait is either slow for
    # everyone or too short on a cold subscription.
    waited = 0.0
    while waited < 4.0:
        ib.sleep(0.5)
        waited += 0.5
        if all(_px(t) is not None for _, _, t in subs):
            break

    for sym, c, t in subs:
        px = _px(t)
        try:
            ib.cancelMktData(c)
        except Exception:
            pass
        if px is None:
            # Short timeout on purpose: this runs inside the poll that every
            # dashboard endpoint waits on, and a sulking historical farm must
            # never be able to hold the whole snapshot hostage.
            try:
                bars = ib.reqHistoricalData(
                    c, endDateTime="", durationStr="5 D", barSizeSetting="1 day",
                    whatToShow="TRADES", useRTH=True, formatDate=1, timeout=10,
                )
                if bars and bars[-1].close and bars[-1].close > 0:
                    px = round(float(bars[-1].close), 2)
            except Exception as e:
                print(f"[api] {sym}: underlying daily-close fallback failed: {e}")
        if px is not None:
            out[sym] = px
    return out


def _get_ibkr_data(settings: dict) -> dict:
    # Fast path: a warm cache needs no lock and no IBKR round trip.
    now = time.time()
    if _ibkr_cache["data"] and (now - _ibkr_cache["ts"]) < IBKR_CACHE_TTL:
        return _ibkr_cache["data"]

    with _ibkr_lock:
        # Double-checked: several endpoints can miss the cache at the same
        # instant. Without this re-read they all proceed to fetch, which is how
        # a 30s TTL still produced ~99 connects/hour. Whoever loses the race
        # here just takes the winner's fresh result.
        now = time.time()
        if _ibkr_cache["data"] and (now - _ibkr_cache["ts"]) < IBKR_CACHE_TTL:
            return _ibkr_cache["data"]
        return _fetch_ibkr_data(settings, now)


def _fetch_ibkr_data(settings: dict, now: float) -> dict:
    """Populate the IBKR snapshot. Caller MUST hold _ibkr_lock."""
    result      = dict(_IBKR_EMPTY)
    prev        = _ibkr_cache.get("data")  # last snapshot; reused if this fetch blanks
    port        = settings.get("ibkr_port", 4004)
    host        = os.environ.get("IBKR_HOST", "127.0.0.1")
    account_env = settings.get("account") or os.environ.get("ACCOUNT", "")
    acct        = ""

    ib = None
    try:
        ib = _ibkr_connection(host, port)
        accts = ib.managedAccounts()
        acct  = account_env or (accts[0] if accts else "")
        print(f"[api] IBKR connected — accounts: {accts}")
        if acct:
            result["account"] = acct

            # Start the account-level P&L stream early so it has time to populate
            # while accountSummary round-trips below. The IB Gateway's
            # accountSummary does NOT expose UnrealizedPnL/RealizedPnL tags, so
            # reqPnL is the reliable source for the dashboard summary cards.
            acct_pnl = None
            try:
                acct_pnl = ib.reqPnL(acct, "")
            except Exception as pe:
                print(f"[api] reqPnL failed: {pe}")

            # ── Account summary
            summary_dict = {item.tag: item.value for item in ib.accountSummary(acct)}
            print(f"[api] accountSummary tags: {list(summary_dict.keys())}")
            result["account_value"]      = _safe_float(summary_dict.get("NetLiquidation", 0))
            result["buying_power"]       = _safe_float(summary_dict.get("BuyingPower",    0))
            result["settled_cash"]       = _safe_float(summary_dict.get("TotalCashValue", 0))
            # Account-level P&L from reqPnL (accountSummary lacks these tags);
            # fall back to summary tags if the stream hasn't populated. Wait
            # briefly for the first update so a cold call isn't cached at 0.
            if acct_pnl is not None:
                for _ in range(10):
                    if _safe_float(acct_pnl.unrealizedPnL) is not None:
                        break
                    ib.sleep(0.3)
            pnl_unrl = _safe_float(acct_pnl.unrealizedPnL) if acct_pnl else None
            pnl_real = _safe_float(acct_pnl.realizedPnL)   if acct_pnl else None
            # When reqPnL hasn't ticked this cycle, the summary tags are usually
            # absent/0 — which blanks the Unrealized card to +$0.00. Prefer the
            # last good cached value over that 0 so the card holds steady.
            prev_summary = prev.get("account_summary") if prev else None
            if pnl_unrl is None and prev_summary:
                pnl_unrl = _safe_float(prev_summary.get("unrealized_pnl"))
            if pnl_real is None and prev_summary:
                pnl_real = _safe_float(prev_summary.get("realized_pnl"))
            result["unrealized_pnl"]     = (pnl_unrl if pnl_unrl is not None
                                            else _safe_float(summary_dict.get("UnrealizedPnL", 0)))
            result["realized_pnl"]       = (pnl_real if pnl_real is not None
                                            else _safe_float(summary_dict.get("RealizedPnL", 0)))
            try:
                ib.cancelPnL(acct, "")
            except Exception:
                pass
            result["maintenance_margin"] = _safe_float(summary_dict.get("MaintMarginReq", 0))
            result["excess_liquidity"]   = _safe_float(summary_dict.get("AvailableFunds", 0))
            result["account_summary"] = {
                "net_liquidation":    result["account_value"],
                "settled_cash":       result["settled_cash"],
                "unrealized_pnl":     result["unrealized_pnl"],
                "realized_pnl":       result["realized_pnl"],
                "maintenance_margin": result["maintenance_margin"],
                "excess_liquidity":   result["excess_liquidity"],
                "buying_power":       result["buying_power"],
            }
            result["connected"] = True

            # ── Positions via reqPositions (no subscription, no hang)
            pnl_reqs: list = []   # bound before the try so `finally` can always cancel
            try:
                # Use the list reqPositions() RETURNS, not ib.positions().
                # ib.positions() is ib_insync's accumulating cache, and it only
                # drops a contract when IBKR sends an explicit posSize == 0. An
                # assigned or expired option never gets that zero — it simply
                # stops appearing in later snapshots — so it lingers in that dict
                # for the life of the connection. With one long-lived shared
                # connection (v5.2.96) that means forever: on 2026-08-22 all five
                # Aug-21 puts had been assigned Friday, yet every poll still
                # reported them short, double-counting $240,250 of phantom CSP
                # collateral and showing Capital Deployed at 239% instead of 119%.
                # The returned list is exactly what IBKR sent for THIS request.
                # Deduped by (account, conId) first: the returned list is built by
                # appending one entry per position callback, and on 2026-09-14 every
                # option row arrived twice. Un-deduped, that double-counts CSP
                # collateral in Capital Deployed — the 239%-vs-119% failure this
                # gauge exists to catch. See capital.dedupe_positions.
                from capital import dedupe_positions
                raw_positions = dedupe_positions(ib.reqPositions())
                # Drop CLOSED positions. IBKR reports a position that was closed
                # during this session as an explicit position == 0 row, and those
                # rows keep coming back in every later snapshot. They are not
                # holdings and must not reach the table: reqPnLSingle still
                # returns a residual value for the conId, so a sold-out name
                # renders as "position 0" sitting next to a full market value and
                # unrealized P&L. On 2026-08-24 the five stocks the CSP-only box
                # liquidated that morning (AAOI, BE, CBRS, CRDO, NBIS) all showed
                # up that way — AAOI as 0 shares worth $77,742.
                #
                # This is the mirror image of the ghost-option bug fixed in
                # v5.2.101: there the cache never sent the zero, so assigned puts
                # lingered; here IBKR does send it and we were rendering it.
                acct_positions = [
                    pos for pos in raw_positions
                    if not (account_env and pos.account != account_env)
                    and (pos.position or 0) != 0
                ]
                print(f"[api] reqPositions returned {len(raw_positions)} items "
                      f"({len(acct_positions)} open after dropping closed/other-account rows)")

                # ── Per-position market value + unrealized P&L via reqPnLSingle.
                # ib.portfolio() only populates after a reqAccountUpdates stream,
                # which we never start; reqPnLSingle gives IBKR-computed value and
                # unrealizedPnL per conId (correct cost basis/sign), and needs the
                # account's market-data entitlement (OPRA for options).
                pnl_lookup: dict = {}
                for pos in acct_positions:
                    try:
                        pnl_reqs.append((pos.contract.conId,
                                         ib.reqPnLSingle(acct, "", pos.contract.conId)))
                    except Exception as se:
                        print(f"[api] reqPnLSingle failed for {pos.contract.symbol}: {se}")
                # Poll up to ~8s for the PnLSingle streams to tick, breaking
                # early once every stream has a value. A fixed 3s wait was too
                # short on slower boxes: a fresh connection subscribing ~10
                # streams at once frequently missed it, so every price came back
                # NaN and the whole holdings table blanked for that 30s cache
                # window (the "prices disappear then come back" flicker).
                waited = 0.0
                while waited < 8.0:
                    ib.sleep(0.5)
                    waited += 0.5
                    if pnl_reqs and all(
                        _safe_float(s.value) is not None for _, s in pnl_reqs
                    ):
                        break
                for con_id, single in pnl_reqs:
                    pnl_lookup[con_id] = single
                _cancel_pnl_singles(ib, acct, pnl_reqs)
                pnl_reqs = []

                portfolio = []
                for pos in acct_positions:
                    c        = pos.contract
                    is_opt   = c.secType == "OPT"
                    single   = pnl_lookup.get(c.conId)
                    mult     = _safe_float(c.multiplier, 0) or (100 if is_opt else 1)
                    mkt_val  = _safe_float(single.value)         if single else None
                    unrl     = _safe_float(single.unrealizedPnL) if single else None
                    # Derive per-share price from total value: value / (position * multiplier)
                    denom    = (pos.position or 0) * mult
                    mkt_px   = round(mkt_val / denom, 4) if (mkt_val is not None and denom) else None
                    # IBKR avgCost for options is the per-contract dollar cost (premium ×
                    # multiplier); divide by the multiplier so Avg Price is per-share and
                    # directly comparable to marketPrice (Price). Stocks are unaffected.
                    avg_cost = _safe_float(pos.avgCost, 4)
                    if is_opt and avg_cost is not None and mult:
                        avg_cost = round(avg_cost / mult, 4)
                    portfolio.append({
                        "symbol":        c.symbol,
                        "secType":       c.secType,
                        "right":         c.right if is_opt else None,
                        "strike":        _safe_float(c.strike, 4) if is_opt else None,
                        "expiry":        c.lastTradeDateOrContractMonth if is_opt else None,
                        "position":      _safe_float(pos.position, 0),
                        "avgCost":       avg_cost,
                        "marketPrice":   mkt_px,
                        "marketValue":   mkt_val,
                        "unrealizedPNL": unrl,
                    })
                portfolio.sort(key=lambda x: (0 if x["secType"] == "STK" else 1, x["symbol"]))
                # Don't clobber good prices with blanks: if a PnLSingle stream
                # still didn't tick, reuse the last cached price for that exact
                # contract (flagged stale) instead of rendering "—". Self-heals
                # on the next cycle that ticks.
                if prev:
                    def _pkey(x):
                        return (x.get("symbol"), x.get("secType"), x.get("strike"),
                                x.get("right"), x.get("expiry"))
                    prev_by_key = {_pkey(p): p for p in prev.get("portfolio", [])}
                    for item in portfolio:
                        if item["marketPrice"] is None:
                            old = prev_by_key.get(_pkey(item))
                            if old and old.get("marketPrice") is not None:
                                item["marketPrice"]   = old["marketPrice"]
                                item["marketValue"]   = old.get("marketValue")
                                item["unrealizedPNL"] = old.get("unrealizedPNL")
                                item["priceStale"]    = True

                # ── Underlying price per option row ─────────────────────────
                # An option row on its own never says whether the stock is
                # anywhere near the strike, which is the one thing worth knowing
                # at a glance. Only symbols we don't already hold as stock need
                # their own quote — a STK row's marketPrice IS the underlying.
                try:
                    stk_px = {it["symbol"]: it["marketPrice"] for it in portfolio
                              if it["secType"] == "STK" and it.get("marketPrice") is not None}
                    need = sorted({it["symbol"] for it in portfolio
                                   if it["secType"] == "OPT" and it["symbol"] not in stk_px})
                    stk_px.update(_underlying_prices(ib, need))
                    for it in portfolio:
                        it["underlyingPrice"] = stk_px.get(it["symbol"])
                    # Same rule as the option prices above: hold the last good
                    # value rather than blanking the row on one silent tick.
                    if prev:
                        prev_px = {p.get("symbol"): p.get("underlyingPrice")
                                   for p in prev.get("portfolio", [])
                                   if p.get("underlyingPrice") is not None}
                        for it in portfolio:
                            if it.get("underlyingPrice") is None:
                                it["underlyingPrice"] = prev_px.get(it["symbol"])
                except Exception as ue:
                    print(f"[api] underlying price fetch failed: {ue}")

                result["portfolio"] = portfolio

                # Committed capital, derived from the LIVE broker positions we
                # just read — never from state.json. On 2026-08-17 state was
                # missing a filled CSP, so a state-sourced version of this gauge
                # would have shown a comfortable 93% while the account was ~$25k
                # onto margin. See capital.py.
                try:
                    from capital import compute_deployed, from_api_portfolio
                    # Parked cash-sweep shares are deployed capital but are NOT
                    # wheel stock backing a covered call — they are idle cash
                    # parked until Friday. Pass the instrument so it gets its own
                    # bucket instead of inflating the CC-backed figure.
                    _park = (load_state().get("cash_park") or {})
                    _park_sym = _park.get("instrument") if _park.get("status") == "open" else None
                    result["deployed"] = compute_deployed(
                        from_api_portfolio(portfolio),
                        cash=result.get("settled_cash"),
                        net_liq=result.get("account_value"),
                        park_symbol=_park_sym,
                    )
                except Exception as de:
                    print(f"[api] deployed-capital calc failed: {de}")

                # Account-level Unrealized P&L: prefer the SUM of the per-position
                # values (which we already have and which match the holdings
                # table) over the separate account-level reqPnL stream. reqPnL
                # frequently hands back a PARTIAL aggregate before every position
                # sums in — on the live box it briefly flipped the card from
                # -$5,047 to +$22 between refreshes. Only override when every
                # position has a value, so the card always equals the table.
                pos_unrl = [it.get("unrealizedPNL") for it in portfolio]
                if pos_unrl and all(v is not None for v in pos_unrl):
                    result["unrealized_pnl"] = round(sum(pos_unrl), 2)
                    if result.get("account_summary"):
                        result["account_summary"]["unrealized_pnl"] = result["unrealized_pnl"]
            except Exception as pe:
                print(f"[api] Positions fetch failed (account_summary preserved): {pe}")
            finally:
                # This except swallows the error and the run continues, so the
                # connection survives — meaning any PnLSingle stream still open
                # here would accumulate on every poll. Cancel unconditionally.
                _cancel_pnl_singles(ib, acct, pnl_reqs)

        print(f"[api] net_liq={result['account_value']}  "
              f"unrealized={result['unrealized_pnl']}  "
              f"positions={len(result['portfolio'])}")
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        print(f"[api] IBKR fetch failed — {msg}")
        traceback.print_exc()
        result["error"] = msg
        # Never hold on to a connection we just failed on — a half-dead IB object
        # would fail every subsequent poll the same way. Dropping it also clears
        # any subscription that leaked before the error. The next poll rebuilds.
        _drop_ibkr_connection()
    # NOTE: no disconnect on success — the connection is deliberately persistent
    # (see _ibkr_connection). Disconnecting here is what created a new client
    # registration on every poll.

    # Feed the Dashboard's account-value chart (nav_history). Only a real read
    # of a known account counts — a failed fetch leaves account_value None.
    if result.get("account") and result.get("account_value"):
        try:
            nav_history.record(result["account"], result["account_value"])
        except Exception as e:
            print(f"[api] nav_history record failed: {e}")

    _ibkr_cache["data"] = result
    _ibkr_cache["ts"]   = now
    return result

def _scheduler_pid() -> Optional[int]:
    if CONTAINERIZED:
        try:
            hb = json.loads(HEARTBEAT_FILE.read_text())
            ts = datetime.fromisoformat(hb["timestamp"])
            if datetime.now(PST) - ts < timedelta(minutes=3):
                return 1
        except Exception:
            pass
        return None
    try:
        r = subprocess.run(["pgrep", "-f", "python.*scheduler.py"],
                           capture_output=True, text=True)
        pids = [p.strip() for p in r.stdout.strip().split("\n") if p.strip()]
        return int(pids[0]) if pids else None
    except Exception:
        return None

def _gateway_running(port: int) -> bool:
    if CONTAINERIZED:
        host = os.environ.get("IBKR_HOST", "127.0.0.1")
        try:
            with socket.create_connection((host, port), timeout=3):
                return True
        except OSError:
            return False
    try:
        r = subprocess.run(["lsof", "-ti", f":{port}"], capture_output=True, text=True)
        return bool(r.stdout.strip())
    except Exception:
        return False

def _parse_exec_time(settings: dict) -> tuple:
    try:
        h, m = map(int, settings.get("execution_time", "10:00").split(":"))
        return h, m
    except Exception:
        return 10, 0

def _next_execution() -> str:
    settings = load_settings()
    exec_h, exec_m = _parse_exec_time(settings)
    now = datetime.now(PST)

    def _exec_day_for_monday(monday_dt: datetime) -> datetime:
        """Return the execution datetime for the week whose Monday is monday_dt."""
        t = monday_dt.replace(hour=exec_h, minute=exec_m, second=0, microsecond=0)
        if is_market_holiday(t.date()):
            t = t + timedelta(days=1)   # shift to Tuesday
        return t

    # This week's Monday (go back to Monday regardless of current weekday)
    this_monday = now - timedelta(days=now.weekday())
    target = _exec_day_for_monday(this_monday)

    # If we've already passed this week's execution, advance to next week
    if now >= target:
        next_monday = this_monday + timedelta(days=7)
        target = _exec_day_for_monday(next_monday)

    return target.isoformat()


def _build_diag() -> dict:
    """Fast system health check — file reads + TCP probe only, no IBKR API calls."""
    checks = []
    overall = "ok"

    def check(name, status, detail, log_snippet=None, reset_available=False):
        nonlocal overall
        entry = {"name": name, "status": status, "detail": detail}
        if log_snippet is not None:
            entry["log_snippet"] = log_snippet
        if reset_available:
            entry["reset_available"] = True
        checks.append(entry)
        if status == "error" and overall != "error":
            overall = "error"
        elif status == "warn" and overall == "ok":
            overall = "warn"

    settings = load_settings()
    port = settings.get("ibkr_port", 4004)
    now = datetime.now(PST)

    # ── 1. Scheduler heartbeat ─────────────────────────────────
    try:
        hb = json.loads(HEARTBEAT_FILE.read_text())
        ts = datetime.fromisoformat(hb["timestamp"])
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=PST)
        age_sec = (now - ts).total_seconds()
        if age_sec < 180:
            check("Scheduler", "ok", f"Running — heartbeat {int(age_sec)}s ago")
        elif age_sec < 600:
            check("Scheduler", "warn", f"Heartbeat stale — {int(age_sec / 60)}m ago (may be restarting)")
        else:
            check("Scheduler", "error", f"Heartbeat stale — {int(age_sec / 60)}m ago (scheduler may be down)")
    except FileNotFoundError:
        check("Scheduler", "error", "No heartbeat file found — scheduler has never run")
    except Exception as e:
        check("Scheduler", "error", f"Could not read heartbeat: {e}")

    # ── 2. IB Gateway — port probe + container state + login status ───
    gw_up    = _gateway_running(port)
    gw_info  = _get_gateway_detail(port)
    login_st = gw_info["login_status"]
    c_state  = gw_info["container_state"]
    c_exit   = gw_info["exit_code"]
    # Always fetch live logs so the snippet is available regardless of gateway state.
    # Fall back to cached lines from gateway_status.json if the container isn't running.
    live_logs = _fetch_recent_gateway_logs(15)
    snippet   = live_logs if live_logs else (gw_info["recent_lines"] or [])

    if gw_up:
        if login_st == "locked":
            check("IB Gateway", "error",
                  f"Port {port} open but account locked out — reset IBKR password, then restart gateway",
                  snippet)
        elif login_st == "failed":
            check("IB Gateway", "error",
                  f"Port {port} open but login failed — check IBKR credentials in Settings",
                  snippet)
        else:
            mode = "live" if port in (4001, 4003) else "paper"
            check("IB Gateway", "ok", f"Reachable on port {port} ({mode})", snippet)
    else:
        # Port not reachable — give the most specific reason we have
        if c_state == "not_found":
            check("IB Gateway", "error",
                  f"Container not found — run: {_compose_hint('up', '-d')}",
                  snippet)
        elif c_state == "exited":
            code_str = f" (exit code {c_exit})" if c_exit is not None else ""
            if c_exit == 4:
                check("IB Gateway", "error",
                      f"Gateway version mismatch{code_str} — installed version not found. "
                      "Use Reset Installation below to reinstall.",
                      snippet, reset_available=True)
            else:
                check("IB Gateway", "error",
                      f"Container stopped{code_str} — run: {_compose_hint('restart', 'ib_gateway')}",
                      snippet)
        elif c_state == "restarting":
            check("IB Gateway", "warn",
                  "Container is restarting — wait 60–90 s then run diagnostics again",
                  snippet)
        elif login_st == "locked":
            check("IB Gateway", "error",
                  "Account locked out — reset IBKR password in Client Portal, then restart gateway",
                  snippet)
        elif login_st == "failed":
            check("IB Gateway", "error",
                  "Login failed — check IBKR username / password in Settings",
                  snippet)
        elif login_st == "ok":
            # Was logged in, now port gone — probably mid-restart
            check("IB Gateway", "warn",
                  f"Port {port} not reachable — gateway may be restarting (was logged in previously)",
                  snippet)
        else:
            check("IB Gateway", "error",
                  f"Not reachable on port {port} — check that IB Gateway is running",
                  snippet)

    # Remember where the IB Gateway entry sits so we can downgrade it later
    # if ib_insync fails to connect (port open but login not complete).
    gw_check_idx = len(checks) - 1

    # ── 2b. Scheduler port vs settings port mismatch ───────────
    # Read PID 1's environ — that's the scheduler.py process the entrypoint
    # exec'd, carrying the IBKR_PORT the entrypoint derived from
    # /data/gw_trading_mode. A plain `echo $IBKR_PORT` via docker exec would
    # spawn a fresh shell with the stale container-level env (compose default)
    # and report a false mismatch even when the scheduler is on the right port.
    try:
        import subprocess as _sp
        _sched_port_raw = _sp.run(
            ["docker", "exec", "yrvi-scheduler-1", "sh", "-c",
             "tr '\\0' '\\n' < /proc/1/environ | sed -n 's/^IBKR_PORT=//p'"],
            capture_output=True, text=True, timeout=5
        ).stdout.strip()
        if _sched_port_raw:
            _sched_port = int(_sched_port_raw)
            if _sched_port != port:
                _sched_mode = "live" if _sched_port in (4001, 4003) else "paper"
                _settings_mode = "live" if port in (4001, 4003) else "paper"
                check("Port Mismatch", "error",
                      f"Scheduler is using port {_sched_port} ({_sched_mode}) but settings say port {port} ({_settings_mode}) — "
                      f"switch trading mode in Settings (or restart the scheduler) to re-sync")
            else:
                check("Port Config", "ok", f"Scheduler and settings both on port {port}")
    except Exception:
        pass  # non-fatal — skip if docker CLI unavailable

    # ── 3. Last CSP execution ──────────────────────────────────
    try:
        state = load_state()
        run_date = state.get("run_date")
        if run_date:
            ts = datetime.fromisoformat(run_date)
            filled = state.get("filled_count", 0)
            premium = state.get("total_premium", 0)
            age_days = (now.replace(tzinfo=None) - ts.replace(tzinfo=None)).days
            detail = f"{ts.strftime('%a %b %-d')} — {filled} fill(s), ${premium:,.0f} premium"
            check("Last CSP Run", "ok" if age_days <= 14 else "warn", detail)
        else:
            check("Last CSP Run", "ok", "Not yet run — will execute automatically on the first Monday at 10:00 AM")
    except Exception as e:
        check("Last CSP Run", "warn", f"Could not read state: {e}")

    # ── 4. Last wheel check ────────────────────────────────────
    try:
        ctx = load_state().get("monday_context", {})
        updated = ctx.get("updated")
        if updated:
            ts = datetime.fromisoformat(updated)
            check("Last Wheel Check", "ok", ts.strftime("%a %b %-d at %-I:%M %p"))
        else:
            check("Last Wheel Check", "ok", "Not yet run — will execute automatically on the first Monday at 9:55 AM")
    except Exception as e:
        check("Last Wheel Check", "warn", f"Could not read state: {e}")

    # ── 5. Market status today ─────────────────────────────────
    today = now.date()
    if is_market_holiday(today):
        from market_calendar import nyse_holidays
        from datetime import timedelta as td
        next_open = today + td(days=1)
        while is_market_holiday(next_open) or next_open.weekday() >= 5:
            next_open += td(days=1)
        check("Market Today", "warn",
              f"Holiday — market closed. Next open: {next_open.strftime('%a %b %-d')}")
    elif today.weekday() >= 5:
        check("Market Today", "ok", "Weekend — market closed")
    else:
        check("Market Today", "ok", "Open — regular trading day")

    # ── 6. Version ─────────────────────────────────────────────
    version_file = BASE_DIR / "VERSION"
    version = version_file.read_text().strip() if version_file.exists() else "unknown"
    check("Version", "ok", f"v{version}")

    # IB Gateway / TWS build version — read from the ib_gateway container env
    # via docker inspect (the IBKR API only exposes the protocol serverVersion,
    # not the Gateway build). Surfacing it here makes a future version skew
    # visible at a glance instead of a mystery exit-4 crash.
    gw_ver = _get_gateway_tws_version()
    if gw_ver:
        check("Gateway Version", "ok", gw_ver)

    # ── 7 & 8. Live market data (SPY stock + options) ──────────
    # Only runs when gateway is reachable; adds ~10s to total diag time.
    if _gateway_running(port):
        host = os.environ.get("IBKR_HOST", "127.0.0.1")
        try:
            asyncio.get_event_loop()
        except RuntimeError:
            asyncio.set_event_loop(asyncio.new_event_loop())

        from ib_insync import IB, Stock, Option

        def _diag_is_nan(v):
            try:
                return v != v
            except Exception:
                return True

        def _next_friday_str():
            d = datetime.now().date()
            for i in range(1, 10):
                c = d + timedelta(days=i)
                if c.weekday() == 4:
                    return c.strftime("%Y%m%d")

        ib = IB()
        spy_price = None
        stk_q     = None
        connected = False
        try:
            # Fixed id, not random: every distinct client id is retained by the
            # gateway for the life of the JVM (see IBKR_CLIENT_ID_API_STATUS).
            # This probe is short-lived and disconnects, so one id is enough.
            ib.connect(host, port, clientId=IBKR_CLIENT_ID_API_DIAG, timeout=10)
            ib.reqMarketDataType(3)
            connected = True
        except Exception as e:
            err_str = str(e).strip() or "connection refused"
            # Port was open but ib_insync couldn't connect — gateway is up but
            # not logged in yet (bad password, mid-startup, stuck dialog, etc.)
            # Downgrade the IB Gateway row with the most specific reason we have.
            cur_login = _gateway_login_status   # re-read; log monitor may have caught up
            if cur_login == "locked":
                gw_msg = (f"Port {port} open but account locked out — "
                          "reset IBKR password in Client Portal, then restart gateway")
            elif cur_login == "failed":
                gw_msg = (f"Port {port} open but login failed — "
                          "check IBKR credentials in Settings")
            else:
                gw_msg = (f"Port {port} open but API connection failed — "
                          "gateway may still be logging in or password is wrong")
            checks[gw_check_idx]["status"] = "error"
            checks[gw_check_idx]["detail"] = gw_msg
            if snippet:
                checks[gw_check_idx]["log_snippet"] = snippet
            overall = "error"
            check("SPY Price",    "error", f"IBKR connect failed: {err_str[:80]}")
            check("Options Data", "error", "Skipped — IBKR connection failed")

        if connected:
            # ── SPY stock price ────────────────────────────────
            try:
                stk   = Stock("SPY", "SMART", "USD")
                stk_q = ib.qualifyContracts(stk)
                tkr   = ib.reqMktData(stk_q[0], snapshot=False)
                ib.sleep(3)
                ib.cancelMktData(stk_q[0])
                price = tkr.last or tkr.close
                if price and not _diag_is_nan(price):
                    spy_price = price
                    # Label the feed by its actual type rather than assuming
                    # delayed — live accounts with a real-time subscription
                    # report marketDataType 1 and were being mislabeled.
                    _mdt = {1: "real-time", 2: "frozen",
                            3: "delayed", 4: "delayed (frozen)"}
                    mdt_label = _mdt.get(getattr(tkr, "marketDataType", None), "")
                    suffix = f" ({mdt_label})" if mdt_label else ""
                    check("SPY Price", "ok", f"${price:.2f}{suffix}")
                else:
                    check("SPY Price", "warn", "No price data — market may be closed")
            except Exception as e:
                check("SPY Price", "error", str(e)[:100])

            # ── SPY options bid/ask/delta ──────────────────────
            try:
                expiry = _next_friday_str()
                strikes = []
                if stk_q:
                    try:
                        chains = ib.reqSecDefOptParams("SPY", "", "STK", stk_q[0].conId)
                        ib.sleep(1)
                        # reqSecDefOptParams can return several SMART entries —
                        # including a degenerate single-strike/single-expiry
                        # artifact. Picking the first SMART match lands the probe
                        # on an illiquid far-dated strike with no quote, which
                        # false-flags healthy real-time data as "no bid/ask".
                        # Choose the richest chain (most strikes, then expiries).
                        smart = [c for c in chains if c.exchange == "SMART"]
                        chain = max(smart or chains,
                                    key=lambda c: (len(c.strikes), len(c.expirations)),
                                    default=None)
                        if chain:
                            strikes = sorted(chain.strikes)
                            fridays = sorted(e for e in chain.expirations
                                            if datetime.strptime(e, "%Y%m%d").weekday() == 4
                                            and e >= expiry)
                            if fridays and expiry not in chain.expirations:
                                expiry = fridays[0]
                    except Exception:
                        pass

                # Pick a near-the-money put (~3% OTM) — it has a liquid,
                # two-sided market. A deep-OTM strike (e.g. 10% OTM on low-vol
                # SPY with a short expiry) is near-worthless with no bid
                # (bid = -1), which would false-flag perfectly healthy data as
                # "no bid/ask". Compute the target directly and only trust the
                # chain's strike list if it has one genuinely close to it.
                if spy_price:
                    target = spy_price * 0.97
                    strike = round(target / 5) * 5
                    if strikes:
                        nearest = min(strikes, key=lambda s: abs(s - target))
                        if abs(nearest - target) <= 0.06 * spy_price:
                            strike = nearest
                elif strikes:
                    strike = strikes[len(strikes) // 2]
                else:
                    strike = 750

                contract  = Option("SPY", expiry, strike, "P", "SMART", currency="USD")
                qualified = ib.qualifyContracts(contract)
                if not qualified:
                    raise ValueError(f"Could not qualify SPY {expiry} ${strike:.0f}P")
                contract = qualified[0]

                # The delayed options farm (usopt) takes time to wake up on a
                # fresh connection — a flat 5s wait routinely misses quotes that
                # are perfectly available, false-flagging healthy data as
                # "no bid/ask". The real trader waits 60s for exactly this
                # (see trader.py near market open). Poll up to ~30s here and
                # stop as soon as we have a usable two-sided quote.
                otkr = ib.reqMktData(contract, genericTickList="106", snapshot=False)

                def _greek_delta(t):
                    for g in (t.modelGreeks, t.lastGreeks, t.bidGreeks, t.askGreeks):
                        if g is not None and not _diag_is_nan(g.delta):
                            return g.delta
                    return None

                bid = ask = delta = None
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    ib.sleep(2)
                    bid   = otkr.bid
                    ask   = otkr.ask
                    delta = _greek_delta(otkr)
                    ask_seen = not _diag_is_nan(ask) and ask is not None and ask > 0
                    bid_seen = not _diag_is_nan(bid) and bid is not None and bid > 0
                    # Stop early once the feed is clearly flowing (ask plus a
                    # bid or greeks) — matches the success test below.
                    if ask_seen and (bid_seen or delta is not None):
                        break
                ib.cancelMktData(contract)
                ib.sleep(0.5)

                bid_ok   = not _diag_is_nan(bid)   and bid   is not None and bid   > 0
                ask_ok   = not _diag_is_nan(ask)    and ask   is not None and ask   > 0
                delta_ok = delta is not None and not _diag_is_nan(delta)

                exp_fmt  = f"{expiry[4:6]}/{expiry[6:]}"
                label    = f"SPY {exp_fmt} ${strike:.0f}P"
                delta_str = f" / Δ {delta:.3f}" if delta_ok else ""

                # Data is flowing if we got an ask plus either a bid or greeks.
                # (A valid option always quotes an ask; bid can legitimately be
                # 0/-1 on a very cheap strike, so don't require bid alone.)
                if ask_ok and (bid_ok or delta_ok):
                    bid_str = f"${bid:.2f}" if bid_ok else "—"
                    check("Options Data", "ok",
                          f"{label} — Bid {bid_str} / Ask ${ask:.2f}{delta_str}")
                else:
                    now_et = now.astimezone(ET)
                    outside_hours = (
                        now_et.hour < 9
                        or (now_et.hour == 9 and now_et.minute < 30)
                        or now_et.hour >= 16
                    )
                    market_closed = today.weekday() >= 5 or is_market_holiday(today) or outside_hours
                    if market_closed:
                        check("Options Data", "warn",
                              f"{label} — no bid/ask (market closed — normal outside trading hours)")
                    else:
                        check("Options Data", "error",
                              f"{label} — no bid/ask. Live accounts need a paid OPRA + US stock "
                              f"data subscription (paper is free). See FAQ → \"Market Data Subscriptions\".")
            except Exception as e:
                check("Options Data", "error", str(e)[:120])

            try:
                ib.disconnect()
            except Exception:
                pass
    else:
        check("SPY Price",    "warn", "Skipped — IB Gateway not reachable")
        check("Options Data", "warn", "Skipped — IB Gateway not reachable")

    return {"checks": checks, "overall": overall, "timestamp": now.isoformat()}


# ── Endpoints ─────────────────────────────────────────────────

@app.get("/api/alerts")
def get_alerts(limit: int = 100):
    """Return the in-app alert feed for this box, newest first.

    `latest_id` lets the client compute its own unread count against a
    locally-stored 'last seen' id — no server-side read state, so the feed stays
    per-browser and the api never needs to write on a plain view.
    """
    with _alerts_lock:
        alerts: list = []
        if ALERTS_FILE.exists():
            try:
                alerts = json.loads(ALERTS_FILE.read_text())
            except Exception:
                alerts = []
    recent = alerts[-max(1, min(limit, ALERTS_MAX)):][::-1]
    return {
        "alerts":    recent,
        "latest_id": alerts[-1]["id"] if alerts else 0,
        "count":     len(alerts),
    }


@app.delete("/api/alerts")
def clear_alerts():
    """Clear the in-app alert feed (history only — does not touch Discord)."""
    with _alerts_lock:
        try:
            tmp = ALERTS_FILE.with_name(ALERTS_FILE.name + ".tmp")
            tmp.write_text(json.dumps([]))
            tmp.replace(ALERTS_FILE)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Could not clear alerts: {e}")
    return {"success": True}


# Local, offline fallback pool (public-domain WEB/KJV text). Used only when the
# OurManna fetch fails AND there's no cached verse to fall back to — i.e. a
# brand-new box during a prolonged outage. Rotated by day-of-year so it still
# changes daily instead of showing one verse forever.
# ── Words of Encouragement ──────────────────────────────────────────────────
# A daily Bible verse on the Help page. Fully self-contained: a hand-curated set
# of encouraging verses (World English Bible — public domain, so no attribution
# required) rotated by day-of-year. No external API, no cache, no credentials,
# no network — it can't go stale, get "stuck," or fail offline. The list cycles
# about every four months.
_VERSES = [
    ("Haven’t I commanded you? Be strong and courageous. Don’t be afraid, neither be dismayed: for the Lord your God is with you wherever you go.", "Joshua 1:9"),
    ("Be strong and courageous. Don’t be afraid or scared of them; for the Lord your God himself is who goes with you. He will not fail you nor forsake you.", "Deuteronomy 31:6"),
    ("The Lord himself is who goes before you. He will be with you. He will not fail you nor forsake you. Don’t be afraid. Don’t be discouraged.", "Deuteronomy 31:8"),
    ("Seek the Lord and his strength. Seek his face forever more.", "1 Chronicles 16:11"),
    ("The Lord is my shepherd: I shall lack nothing.", "Psalm 23:1"),
    ("Even though I walk through the valley of the shadow of death, I will fear no evil, for you are with me. Your rod and your staff, they comfort me.", "Psalm 23:4"),
    ("The Lord is my light and my salvation. Whom shall I fear? The Lord is the strength of my life. Of whom shall I be afraid?", "Psalm 27:1"),
    ("The Lord is my strength and my shield. My heart has trusted in him, and I am helped. Therefore my heart greatly rejoices. With my song I will thank him.", "Psalm 28:7"),
    ("The Lord will give strength to his people. The Lord will bless his people with peace.", "Psalm 29:11"),
    ("For his anger is but for a moment. His favor is for a lifetime. Weeping may stay for the night, but joy comes in the morning.", "Psalm 30:5"),
    ("Be strong, and let your heart take courage, all you who hope in the Lord.", "Psalm 31:24"),
    ("I will instruct you and teach you in the way which you shall go. I will counsel you with my eye on you.", "Psalm 32:8"),
    ("I sought the Lord, and he answered me, and delivered me from all my fears.", "Psalm 34:4"),
    ("Oh taste and see that the Lord is good. Blessed is the man who takes refuge in him.", "Psalm 34:8"),
    ("The righteous cry, and the Lord hears, and delivers them out of all their troubles.", "Psalm 34:17"),
    ("The Lord is near to those who have a broken heart, and saves those who have a crushed spirit.", "Psalm 34:18"),
    ("Also delight yourself in the Lord, and he will give you the desires of your heart.", "Psalm 37:4"),
    ("Commit your way to the Lord. Trust also in him, and he will do this.", "Psalm 37:5"),
    ("I waited patiently for the Lord. He turned to me, and heard my cry.", "Psalm 40:1"),
    ("Why are you in despair, my soul? Why are you disturbed within me? Hope in God! For I shall still praise him, the saving help of my countenance, and my God.", "Psalm 42:11"),
    ("God is our refuge and strength, a very present help in trouble.", "Psalm 46:1"),
    ("Be still, and know that I am God. I will be exalted among the nations. I will be exalted in the earth.", "Psalm 46:10"),
    ("Cast your burden on the Lord, and he will sustain you. He will never allow the righteous to be moved.", "Psalm 55:22"),
    ("When I am afraid, I will put my trust in you.", "Psalm 56:3"),
    ("My soul rests in God alone. My salvation is from him.", "Psalm 62:1"),
    ("My flesh and my heart fails, but God is the strength of my heart and my portion forever.", "Psalm 73:26"),
    ("He who dwells in the secret place of the Most High will rest in the shadow of the Almighty.", "Psalm 91:1"),
    ("I will say of the Lord, He is my refuge and my fortress; my God, in whom I trust.", "Psalm 91:2"),
    ("In the multitude of my thoughts within me, your comforts delight my soul.", "Psalm 94:19"),
    ("Praise the Lord, my soul, and don’t forget all his benefits.", "Psalm 103:2"),
    ("The Lord is on my side. I will not be afraid. What can man do to me?", "Psalm 118:6"),
    ("This is the day that the Lord has made. We will rejoice and be glad in it!", "Psalm 118:24"),
    ("Your word is a lamp to my feet, and a light for my path.", "Psalm 119:105"),
    ("My help comes from the Lord, who made heaven and earth.", "Psalm 121:2"),
    ("In the day that I called, you answered me. You encouraged me with strength in my soul.", "Psalm 138:3"),
    ("I will give thanks to you, for I am fearfully and wonderfully made. Your works are wonderful. My soul knows that very well.", "Psalm 139:14"),
    ("Cause me to hear your loving kindness in the morning, for I trust in you. Cause me to know the way in which I should walk, for I lift up my soul to you.", "Psalm 143:8"),
    ("He heals the broken in heart, and binds up their wounds.", "Psalm 147:3"),
    ("Trust in the Lord with all your heart, and don’t lean on your own understanding.", "Proverbs 3:5"),
    ("In all your ways acknowledge him, and he will make your paths straight.", "Proverbs 3:6"),
    ("The Lord’s name is a strong tower: the righteous run to him, and are safe.", "Proverbs 18:10"),
    ("You will keep whoever’s mind is steadfast in perfect peace, because he trusts in you.", "Isaiah 26:3"),
    ("Haven’t you known? Haven’t you heard? The everlasting God, the Lord, The Creator of the ends of the earth, doesn’t faint. He isn’t weary. His understanding is unsearchable.", "Isaiah 40:28"),
    ("He gives power to the weak. He increases the strength of him who has no might.", "Isaiah 40:29"),
    ("But those who wait for the Lord will renew their strength. They will mount up with wings like eagles. They will run, and not be weary. They will walk, and not faint.", "Isaiah 40:31"),
    ("Don’t you be afraid, for I am with you. Don’t be dismayed, for I am your God. I will strengthen you. Yes, I will help you. Yes, I will uphold you with the right hand of my righteousness.", "Isaiah 41:10"),
    ("For I, the Lord your God, will hold your right hand, saying to you, Don’t be afraid. I will help you.", "Isaiah 41:13"),
    ("But now thus says the Lord who created you, Jacob, and he who formed you, Israel: Don’t be afraid, for I have redeemed you. I have called you by your name. You are mine.", "Isaiah 43:1"),
    ("When you pass through the waters, I will be with you; and through the rivers, they will not overflow you. When you walk through the fire, you will not be burned, and flame will not scorch you.", "Isaiah 43:2"),
    ("and even to old age I am he, and even to gray hairs will I carry you. I have made, and I will bear; yes, I will carry, and will deliver.", "Isaiah 46:4"),
    ("For the mountains may depart, and the hills be removed; but my loving kindness shall not depart from you, neither shall my covenant of peace be removed, says the Lord who has mercy on you.", "Isaiah 54:10"),
    ("For you shall go out with joy, and be led out with peace: the mountains and the hills shall break out before you into singing; and all the trees of the fields shall clap their hands.", "Isaiah 55:12"),
    ("and the Lord will guide you continually, and satisfy your soul in dry places, and make strong your bones; and you shall be like a watered garden, and like a spring of water, whose waters don’t fail.", "Isaiah 58:11"),
    ("For I know the thoughts that I think toward you, says the Lord, thoughts of peace, and not of evil, to give you hope and a future.", "Jeremiah 29:11"),
    ("The Lord appeared of old to me, saying, Yes, I have loved you with an everlasting love: therefore with loving kindness have I drawn you.", "Jeremiah 31:3"),
    ("Call to me, and I will answer you, and will show you great things, and difficult, which you don’t know.", "Jeremiah 33:3"),
    ("Ah Lord GOD! Behold, you have made the heavens and the earth by your great power and by your outstretched arm; there is nothing too hard for you.", "Jeremiah 32:17"),
    ("It is because of the Lord’s loving kindnesses that we are not consumed, because his compassion doesn’t fail.", "Lamentations 3:22"),
    ("They are new every morning; great is your faithfulness.", "Lamentations 3:23"),
    ("Don’t rejoice against me, my enemy. When I fall, I will arise. When I sit in darkness, the Lord will be a light to me.", "Micah 7:8"),
    ("The Lord is good, a stronghold in the day of trouble; and he knows those who take refuge in him.", "Nahum 1:7"),
    ("The Lord, your God, is in your midst, a mighty one who will save. He will rejoice over you with joy. He will calm you in his love. He will rejoice over you with singing.", "Zephaniah 3:17"),
    ("See the birds of the sky, that they don’t sow, neither do they reap, nor gather into barns. Your heavenly Father feeds them. Aren’t you of much more value than they?", "Matthew 6:26"),
    ("Therefore don’t be anxious for tomorrow, for tomorrow will be anxious for itself. Each day’s own evil is sufficient.", "Matthew 6:34"),
    ("Come to me, all you who labor and are heavily burdened, and I will give you rest.", "Matthew 11:28"),
    ("Take my yoke upon you, and learn from me, for I am gentle and lowly in heart; and you will find rest for your souls.", "Matthew 11:29"),
    ("For my yoke is easy, and my burden is light.", "Matthew 11:30"),
    ("But Jesus, when he heard the message spoken, immediately said to the ruler of the synagogue, Don’t be afraid, only believe.", "Mark 5:36"),
    ("For everything spoken by God is possible.", "Luke 1:37"),
    ("Don’t be afraid, little flock, for it is your Father’s good pleasure to give you the Kingdom.", "Luke 12:32"),
    ("For God so loved the world, that he gave his one and only Son, that whoever believes in him should not perish, but have eternal life.", "John 3:16"),
    ("Don’t let your heart be troubled. Believe in God. Believe also in me.", "John 14:1"),
    ("Peace I leave with you. My peace I give to you; not as the world gives, give I to you. Don’t let your heart be troubled, neither let it be fearful.", "John 14:27"),
    ("I have told you these things, that in me you may have peace. In the world you have oppression; but cheer up! I have overcome the world.", "John 16:33"),
    ("We know that all things work together for good for those who love God, to those who are called according to his purpose.", "Romans 8:28"),
    ("What then shall we say about these things? If God is for us, who can be against us?", "Romans 8:31"),
    ("No, in all these things, we are more than conquerors through him who loved us.", "Romans 8:37"),
    ("rejoicing in hope; enduring in troubles; continuing steadfastly in prayer.", "Romans 12:12"),
    ("Now may the God of hope fill you with all joy and peace in believing, that you may abound in hope, in the power of the Holy Spirit.", "Romans 15:13"),
    ("No temptation has taken you except what is common to man. God is faithful, who will not allow you to be tempted above what you are able, but will with the temptation also make the way of escape, that you may be able to endure it.", "1 Corinthians 10:13"),
    ("But now faith, hope, and love remain—these three. The greatest of these is love.", "1 Corinthians 13:13"),
    ("Therefore, my beloved brothers, be steadfast, immovable, always abounding in the Lord’s work, because you know that your labor is not in vain in the Lord.", "1 Corinthians 15:58"),
    ("Watch! Stand firm in the faith! Be courageous! Be strong!", "1 Corinthians 16:13"),
    ("Therefore we don’t faint, but though our outward man is decaying, yet our inward man is renewed day by day.", "2 Corinthians 4:16"),
    ("For our light affliction, which is for the moment, works for us more and more exceedingly an eternal weight of glory.", "2 Corinthians 4:17"),
    ("for we walk by faith, not by sight.", "2 Corinthians 5:7"),
    ("And God is able to make all grace abound to you, that you, always having all sufficiency in everything, may abound to every good work.", "2 Corinthians 9:8"),
    ("He has said to me, My grace is sufficient for you, for my power is made perfect in weakness. Most gladly therefore I will rather glory in my weaknesses, that the power of Christ may rest on me.", "2 Corinthians 12:9"),
    ("Let us not be weary in doing good, for we will reap in due season, if we don’t give up.", "Galatians 6:9"),
    ("Now to him who is able to do exceedingly abundantly above all that we ask or think, according to the power that works in us.", "Ephesians 3:20"),
    ("being confident of this very thing, that he who began a good work in you will complete it until the day of Jesus Christ.", "Philippians 1:6"),
    ("In nothing be anxious, but in everything, by prayer and petition with thanksgiving, let your requests be made known to God.", "Philippians 4:6"),
    ("And the peace of God, which surpasses all understanding, will guard your hearts and your thoughts in Christ Jesus.", "Philippians 4:7"),
    ("Finally, brothers, whatever things are true, whatever things are honorable, whatever things are just, whatever things are pure, whatever things are lovely, whatever things are of good report; if there is any virtue, and if there is any praise, think about these things.", "Philippians 4:8"),
    ("I can do all things through Christ, who strengthens me.", "Philippians 4:13"),
    ("My God will supply every need of yours according to his riches in glory in Christ Jesus.", "Philippians 4:19"),
    ("And let the peace of God rule in your hearts, to which also you were called in one body; and be thankful.", "Colossians 3:15"),
    ("And whatever you do, work heartily, as for the Lord, and not for men.", "Colossians 3:23"),
    ("Therefore exhort one another, and build each other up, even as you also do.", "1 Thessalonians 5:11"),
    ("Rejoice always.", "1 Thessalonians 5:16"),
    ("Pray without ceasing.", "1 Thessalonians 5:17"),
    ("In everything give thanks, for this is the will of God in Christ Jesus toward you.", "1 Thessalonians 5:18"),
    ("Now may the Lord of peace himself give you peace at all times in all ways. The Lord be with you all.", "2 Thessalonians 3:16"),
    ("For God didn’t give us a spirit of fear, but of power, love, and self-control.", "2 Timothy 1:7"),
    ("Let us therefore draw near with boldness to the throne of grace, that we may receive mercy, and may find grace for help in time of need.", "Hebrews 4:16"),
    ("let us hold fast the confession of our hope without wavering; for he who promised is faithful.", "Hebrews 10:23"),
    ("Now faith is assurance of things hoped for, proof of things not seen.", "Hebrews 11:1"),
    ("Therefore let us also, seeing we are surrounded by so great a cloud of witnesses, lay aside every weight and the sin which so easily entangles us, and let us run with patience the race that is set before us.", "Hebrews 12:1"),
    ("Be free from the love of money, content with such things as you have, for he has said, I will in no way leave you, neither will I in any way forsake you.", "Hebrews 13:5"),
    ("So that with good courage we say, The Lord is my helper. I will not fear. What can man do to me?", "Hebrews 13:6"),
    ("Jesus Christ is the same yesterday, today, and forever.", "Hebrews 13:8"),
    ("But if any of you lacks wisdom, let him ask of God, who gives to all liberally and without reproach; and it will be given to him.", "James 1:5"),
    ("Blessed is the man who endures temptation, for when he has been approved, he will receive the crown of life, which the Lord promised to those who love him.", "James 1:12"),
    ("Draw near to God, and he will draw near to you. Cleanse your hands, you sinners; and purify your hearts, you double-minded.", "James 4:8"),
    ("Humble yourselves therefore under the mighty hand of God, that he may exalt you in due time.", "1 Peter 5:6"),
    ("casting all your worries on him, because he cares for you.", "1 Peter 5:7"),
    ("But may the God of all grace, who called you to his eternal glory by Christ Jesus, after you have suffered a little while, perfect, establish, strengthen, and settle you.", "1 Peter 5:10"),
    ("You are of God, little children, and have overcome them; because greater is he who is in you than he who is in the world.", "1 John 4:4"),
    ("There is no fear in love; but perfect love casts out fear, because fear has punishment. He who fears is not made perfect in love.", "1 John 4:18"),
    ("He will wipe away from them every tear from their eyes. Death will be no more; neither will there be mourning, nor crying, nor pain, any more. The first things have passed away.", "Revelation 21:4"),
]


# Blue Letter Bible book codes for the books used in _VERSES, so each verse can
# link back to the source (WEB) for verification. All codes verified against
# blueletterbible.org/web/<code>/<ch>/<v>/. Only the books we actually use.
_BLB_CODES = {
    "Joshua": "jos", "Deuteronomy": "deu", "1 Chronicles": "1ch", "Psalm": "psa",
    "Proverbs": "pro", "Isaiah": "isa", "Jeremiah": "jer", "Lamentations": "lam",
    "Micah": "mic", "Nahum": "nah", "Zephaniah": "zep", "Matthew": "mat",
    "Mark": "mar", "Luke": "luk", "John": "jhn", "Romans": "rom",
    "1 Corinthians": "1co", "2 Corinthians": "2co", "Galatians": "gal",
    "Ephesians": "eph", "Philippians": "php", "Colossians": "col",
    "1 Thessalonians": "1th", "2 Thessalonians": "2th", "2 Timothy": "2ti",
    "Hebrews": "heb", "James": "jas", "1 Peter": "1pe", "1 John": "1jo",
    "Revelation": "rev",
}


def _blb_url(reference: str) -> str:
    """Build a Blue Letter Bible (WEB) verse URL from a 'Book C:V' reference."""
    m = re.match(r"^(.*?)\s+(\d+):(\d+)$", reference.strip())
    if not m:
        return ""
    book, chapter, verse = m.group(1), m.group(2), m.group(3)
    code = _BLB_CODES.get(book)
    if not code:
        return ""
    return f"https://www.blueletterbible.org/web/{code}/{chapter}/{verse}/"


@app.get("/api/verse-of-the-day")
def get_verse_of_the_day():
    """Daily 'Words of Encouragement' verse for the Help page.

    Deterministic and fully self-contained: the verse is chosen by day-of-year
    from the curated public-domain (WEB) list above. Same verse all day, a new
    one each day, identical across restarts — no external dependency, no cache.
    Includes a Blue Letter Bible link so the verse can be verified at the source.
    """
    now = datetime.now(PST)
    text, reference = _VERSES[now.timetuple().tm_yday % len(_VERSES)]
    return {
        "text": text,
        "reference": reference,
        "date": now.strftime("%Y-%m-%d"),
        "source_url": _blb_url(reference),
    }


@app.get("/api/status")
def get_status():
    settings = load_settings()
    ibkr = _get_ibkr_data(settings)
    port = settings.get("ibkr_port", 4004)
    state = load_state()
    wheel_count = sum(
        1 for h in state.get("wheel_holdings", []) if h.get("shares", 0) > 0
    )
    return {
        "gateway_running":    _gateway_running(port),
        "scheduler_pid":      _scheduler_pid(),
        "ibkr_connected":     ibkr["connected"],
        "ibkr_error":         ibkr.get("error"),
        "account_value":      ibkr["account_value"],
        "buying_power":       ibkr["buying_power"],
        "settled_cash":       ibkr.get("settled_cash"),
        "unrealized_pnl":     ibkr.get("unrealized_pnl"),
        "net_liquidation":    ibkr.get("account_value"),
        "account":            ibkr["account"],
        "next_execution":       _next_execution(),
        "trading_mode":         settings.get("trading_mode", "paper"),
        # Derived from the live settings on every call, never stored — see
        # tracks.py. A stored label would be a cache that eventually disagrees
        # with the box it claims to describe.
        "track":                resolve_track(settings),
        "dry_run":              settings.get("dry_run", False),
        "execution_time":       settings.get("execution_time", "10:00"),
        "wheel_count":          wheel_count,
        "gateway_login_status": _gateway_login_status,
        "trading_paused":       _trading_paused(),
        # Cash sweep visibility: the open parked position (if any) + the last live
        # decision (buy or skip-with-reason) so the dashboard can show what happened.
        "cash_park":            state.get("cash_park"),
        "cash_park_last_eval":  state.get("cash_park_last_eval"),
        "cash_park_enabled":    settings.get("cash_park_enabled", False),
        **_weekly_token_status(),
    }

@app.get("/api/diag")
def get_diag():
    return _build_diag()


def _monthly_carried_positions(trade_log: list, shown: list, portfolio: list,
                               ibkr_live: bool) -> list:
    """Position cards for monthly puts opened in an earlier week of this cycle.

    Source is trade_log.json (unexpired short puts, real fills only), minus any
    ticker the state already shows. With IBKR connected, a put must still be held
    — one bought back early drops off; with IBKR down, the log is shown as is.
    """
    today = datetime.now(PST).strftime("%Y%m%d")
    shown_tickers = {p.get("ticker") for p in shown
                     if p.get("status") in ("filled", "partial_fill")}
    held = {(i.get("symbol"), i.get("expiry"), i.get("strike"))
            for i in portfolio if i.get("right") == "P" and (i.get("position") or 0) < 0}
    px = {i.get("symbol"): i.get("underlyingPrice") for i in portfolio
          if i.get("underlyingPrice") is not None}

    cards = []
    for rec in trade_log:
        sym, exp, strike = rec.get("symbol"), str(rec.get("expiry") or ""), rec.get("strike")
        if (rec.get("right") != "P" or rec.get("dry_run") or not strike
                or exp < today or sym in shown_tickers):
            continue
        if ibkr_live and (sym, exp, strike) not in held:
            continue
        contracts = rec.get("contracts") or 0
        prem      = rec.get("premium_per_contract")
        try:
            expiry_str = datetime.strptime(exp, "%Y%m%d").strftime("%a, %d %b %Y 00:00:00 GMT")
        except ValueError:
            expiry_str = exp
        shown_tickers.add(sym)
        cards.append({
            "ticker":               sym,
            "strike":               strike,
            "premium":              prem,
            "expiry":               expiry_str,
            "contracts":            contracts,
            "capital_used":         round(strike * 100 * contracts, 2),
            "premium_total":        rec.get("total_premium"),
            "yield_pct":            round(prem / strike * 100, 4) if prem else None,
            "latest_price":         px.get(sym),
            "status":               "filled",
            "fill_price":           prem,
            "fill_yield_pct":       round(prem / strike * 100, 4) if prem else None,
            "premium_collected":    rec.get("total_premium") or 0,
            "exec_timestamp":       rec.get("entry_date"),
            "delta_at_entry":       rec.get("delta_at_entry"),
            "iv_at_entry":          rec.get("iv_at_entry"),
            "stock_price_at_entry": rec.get("stock_price_at_entry"),
            "buffer_pct_at_entry":  rec.get("buffer_pct_at_entry"),
            "carried":              True,
        })
    return cards


@app.get("/api/positions")
def get_positions():
    state = load_state()
    positions = state.get("positions", [])
    executions = state.get("executions", [])
    exec_map = {e.get("ticker"): e for e in executions if "ticker" in e}

    # Load trade_log once — used for both positions and portfolio enrichment
    _backfill_trade_log()
    trade_log = load_trade_log()
    tl_by_ticker: dict = {}
    tl_index: dict = {}
    for rec in trade_log:
        tl_by_ticker[rec.get("symbol")] = rec
        k = (rec.get("symbol"), rec.get("expiry"), rec.get("strike"), rec.get("right"))
        tl_index[k] = rec

    enriched = []
    for p in positions:
        ex  = exec_map.get(p["ticker"], {})
        tl  = tl_by_ticker.get(p["ticker"], {})
        fill_price       = ex.get("fill_price")
        strike           = p.get("strike")
        fill_yield_pct   = round(fill_price / strike * 100, 4) if (fill_price and strike) else None
        stock_at_entry   = tl.get("stock_price_at_entry") or ex.get("stock_price_at_entry")
        buffer_at_entry  = tl.get("buffer_pct_at_entry")
        enriched.append({
            **p,
            "status":                ex.get("status", "unknown"),
            "fill_price":            fill_price,
            "fill_yield_pct":        fill_yield_pct,
            "order_type":            ex.get("order_type"),
            "premium_collected":     ex.get("premium_collected", 0),
            "simulated":             ex.get("simulated", False),
            "exec_timestamp":        ex.get("exec_timestamp") or ex.get("timestamp"),
            "delta_at_entry":        tl.get("delta_at_entry") or ex.get("delta_at_entry"),
            "iv_at_entry":           tl.get("iv_at_entry") or ex.get("iv_at_entry"),
            "stock_price_at_entry":  stock_at_entry,
            "buffer_pct_at_entry":   buffer_at_entry,
        })

    cc_index = _cc_trade_log_index(trade_log)
    wheel_holdings = [
        _enrich_wheel_holding(h, cc_index) for h in state.get("wheel_holdings", [])
    ]

    settings = load_settings()
    ibkr = _get_ibkr_data(settings)

    portfolio = ibkr.get("portfolio", [])
    enriched_portfolio = []
    for item in portfolio:
        tl_key = (item.get("symbol"), item.get("expiry"), item.get("strike"), item.get("right"))
        tl = tl_index.get(tl_key, {})
        buf = tl.get("buffer_pct_at_entry")
        # A CC's buffer was logged with the PUT formula (px − K) before v5.2.125,
        # so an OTM call reads negative — "ITM at entry" — in the Entry Buffer %
        # column. Same denominator, so negating a legacy row is exact. New rows
        # carry stock_price_at_entry and are already in the call convention.
        if (buf is not None and item.get("right") == "C"
                and tl.get("stock_price_at_entry") is None):
            buf = -buf
        enriched_portfolio.append({
            **item,
            "delta_at_entry":       tl.get("delta_at_entry"),
            "iv_at_entry":          tl.get("iv_at_entry"),
            "buffer_pct_at_entry":  buf,
            "premium_per_contract": tl.get("premium_per_contract"),
            "total_premium":        tl.get("total_premium"),
        })

    # Monthly track: a put sold on the entry Monday stays open ~4–5 weeks, but the
    # off-window Mondays clear state["positions"] (deliberately — the Discord weekly
    # post and Trade-History "Current Week" are week-scoped). Rebuild the cards from
    # the durable trade_log so they stay on the dashboard until the puts expire.
    import tenor
    if tenor.active(settings) == tenor.MONTHLY:
        enriched += _monthly_carried_positions(trade_log, enriched, portfolio,
                                               ibkr.get("account_summary") is not None)

    return {
        "positions":       enriched,
        "csp_positions":   enriched,
        "wheel_holdings":  wheel_holdings,
        "weekly_pnl":      state.get("weekly_pnl", {}),
        "run_date":        state.get("run_date"),
        "monday_context":  state.get("monday_context", {}),
        "portfolio":       enriched_portfolio,
        "account_summary": ibkr.get("account_summary"),  # None when IBKR disconnected
        # Committed capital, computed from the live broker positions in the same
        # snapshot — never from state.json. None when IBKR is unreachable.
        "deployed":        ibkr.get("deployed"),
        "excluded_tickers": load_settings().get("excluded_tickers", []),
    }

@app.get("/api/performance")
def get_performance():
    settings = load_settings()
    ytd = load_ytd()
    initial_fund_budget = settings.get("fund_budget", 250_000)
    compound_enabled    = settings.get("compound_enabled", True)
    goal_pct            = settings.get("goal_pct", 0.24)

    # Net Liq drives both the compound yield denominator AND the account-value
    # growth bar, so fetch it once regardless of compound mode.
    cached  = _ibkr_cache.get("data")
    net_liq = cached.get("account_value") if cached else None

    if compound_enabled:
        # Use net_liq for yield display — buying_power reflects only undeployed cash
        # and is misleading as a fund-size denominator when capital is tied up in CSPs.
        budget = net_liq or initial_fund_budget
    else:
        budget = initial_fund_budget

    # The GOAL is anchored to contributed capital (fund_budget), NOT net_liq —
    # the target must not chase the account around as it grows or shrinks.
    capital        = initial_fund_budget
    annual_target  = round(capital * goal_pct)          # premium income goal ($)
    account_target = round(capital * (1 + goal_pct))    # total account-value target
    monthly_target = round(annual_target / 12)          # 2%/month at the 24% default
    net_growth     = round(net_liq - capital, 2) if net_liq is not None else None
    net_growth_pct = (round(net_growth / capital * 100, 2)
                      if net_liq is not None and capital else None)

    raw_weeks = ytd.get("weeks", [])
    # Normalize and recompute yield_pct against current budget so stale stored
    # values (computed with old/default fund_budget) are always corrected.
    weeks = [
        {**w,
         "premium_collected": w.get("premium_collected", w.get("realized", 0)),
         "shares_sold_pnl":   w.get("shares_sold_pnl", 0),
         "total_realized":    w.get("total_realized", w.get("realized", 0)),
         "yield_pct":         round(
             w.get("premium_collected", w.get("realized", 0)) / budget * 100, 3
         ) if budget else w.get("yield_pct", 0)}
        for w in raw_weeks
    ]
    total = ytd.get("total_premium", 0.0)
    total_realized = round(sum(w["total_realized"] for w in weeks), 2)
    weeks_traded = ytd.get("weeks_traded", 0)
    avg_yield = (total / weeks_traded / budget * 100) if weeks_traded and budget else 0.0
    progress_pct = (total / annual_target * 100) if annual_target else 0.0

    def _fix_week_yield(w):
        if not w:
            return w
        prem = w.get("premium_collected", w.get("realized", 0))
        return {**w, "yield_pct": round(prem / budget * 100, 3) if budget else w.get("yield_pct", 0)}

    return {
        "weeks":          weeks,
        "total_premium":  total,
        "total_realized": total_realized,
        "weeks_traded":   weeks_traded,
        "avg_yield_pct":  round(avg_yield, 3),
        "best_week":      _fix_week_yield(ytd.get("best_week")),
        "worst_week":     _fix_week_yield(ytd.get("worst_week")),
        "annual_target":  annual_target,
        "progress_pct":   round(progress_pct, 1),
        "capital":        capital,
        "goal_pct":       goal_pct,
        "account_target": account_target,
        "monthly_target": monthly_target,
        "net_liq":        net_liq,
        "net_growth":     net_growth,
        "net_growth_pct": net_growth_pct,
    }

@app.get("/api/account-history")
def account_history():
    """Net Liq history for the Dashboard's period chart (5D/1M/…/All), for the
    account the api is connected to right now, plus the fund's starting point.

    "Started with" is the Fund Budget setting at the date of the first traded
    week — the app has no record of deposits, so "All" measures from there.
    """
    settings = load_settings()
    cached   = _ibkr_cache.get("data") or {}
    account  = cached.get("account") or settings.get("account") or ""
    ytd      = load_ytd()
    weeks    = ytd.get("weeks", [])
    hist     = nav_history.history(account) if account else {"daily": [], "intraday": []}
    return {
        "account":        account,
        "trading_mode":   settings.get("trading_mode", "paper"),
        "capital":        settings.get("fund_budget", 250_000),
        "inception_date": min(w["week_start"] for w in weeks) if weeks else None,
        "net_liq":        cached.get("account_value"),
        "daily":          hist["daily"],
        "intraday":       hist["intraday"],
        "market_open":    nav_history.market_open_now(),
        "backfill":       _nav_backfill_status,
    }


@app.post("/api/account-history/backfill")
def account_history_backfill():
    """Run the IBKR Flex daily-NAV backfill now (it also runs once a day)."""
    return _nav_backfill()


# The last Run Screener result, so leaving This Week (or reloading, or opening it on
# another device) doesn't throw away a 1–2 min preview. File-backed for the same
# reason as ALERTS_FILE: the api restarts on upgrades and trading-mode switches.
LAST_SCREENER_FILE = (
    Path("/data/last_screener.json") if CONTAINERIZED
    else BASE_DIR / "last_screener.json"
)
# When the preview in flight started (None when idle). The request keeps running
# server-side after the browser navigates away, so a page that comes back can show
# "still running" and pick up the result instead of starting a second preview on
# the same IBKR client id.
_screener_running = {"started_at": None}
_screener_lock    = threading.Lock()


def _save_last_screener(result: dict, trading_mode: str) -> None:
    try:
        tmp = LAST_SCREENER_FILE.with_name(LAST_SCREENER_FILE.name + ".tmp")
        tmp.write_text(json.dumps({"trading_mode": trading_mode, "result": result}, default=str))
        tmp.replace(LAST_SCREENER_FILE)
    except Exception as e:
        logger.warning(f"Could not save last screener result: {e}")


@app.get("/api/screener/last")
def last_screener():
    """The last saved Run Screener result (or null) and whether one is running now.
    A result saved under the other trading mode is not returned — a paper preview
    must never show on a live box."""
    result = None
    try:
        if LAST_SCREENER_FILE.exists():
            saved = json.loads(LAST_SCREENER_FILE.read_text())
            if saved.get("trading_mode") == load_settings().get("trading_mode", "paper"):
                result = saved.get("result")
    except Exception as e:
        logger.warning(f"Could not read last screener result: {e}")
    return {"result": result, "running_since": _screener_running["started_at"]}


@app.get("/api/screener")
def run_screener():
    """
    Preview the FULL Monday sequence (wheel check + CSP pipeline) with zero side
    effects — a dry run of exactly what the scheduler / Run Now will execute.
    Connects to IBKR to query option chains for the covered-call decisions, so it
    takes ~20–40s. Places no orders, writes no state, posts no Discord. The result
    is saved for GET /api/screener/last (a UI cache, not trading state).
    """
    with _screener_lock:
        if _screener_running["started_at"]:
            raise HTTPException(status_code=409, detail="A screener preview is already running")
        _screener_running["started_at"] = datetime.now(PST).isoformat()
    try:
        return _run_screener()
    finally:
        _screener_running["started_at"] = None


def _run_screener():
    settings = load_settings()
    try:
        import importlib, sys
        for mod_name in ["config", "screener", "position_sizer", "trader",
                         "wheel_manager", "monday_runner"]:
            if mod_name in sys.modules:
                importlib.reload(sys.modules[mod_name])
        from monday_runner import run_monday

        initial_fund_budget = settings.get("fund_budget", 250_000)
        compound_enabled    = settings.get("compound_enabled", True)

        # Pass cached account summary so the dry preview needs no extra IBKR
        # connection for budgeting (min(bp, net_liq) — see scheduler for rationale).
        account_summary = None
        cached       = _ibkr_cache.get("data")
        buying_power = cached.get("buying_power") if cached else None
        net_liq      = cached.get("account_value") if cached else None
        if compound_enabled and buying_power and net_liq:
            account_summary = (min(buying_power, net_liq), net_liq)

        outcome = run_monday(dry_run=True, account_summary=account_summary)
        wheel   = outcome.get("wheel", {})
        csp     = outcome.get("csp", {})
        cash_park_eval = outcome.get("cash_park")

        positions     = csp.get("positions", [])
        total_premium = csp.get("total_premium", 0)
        total_capital = csp.get("total_capital", 0)

        # Roll the Monday covered calls into a combined top-line (CSP + CC) so the
        # dashboard summary is the whole plan, mirroring the Discord weekly plan.
        from discord_poster import wheel_plan_totals
        wheel_activity   = wheel.get("wheel_activity", [])
        cc_capital, _    = wheel_plan_totals(wheel_activity)
        cc_premium       = wheel.get("cc_premium", 0.0)
        combined_capital = total_capital + cc_capital
        combined_premium = total_premium + cc_premium

        # Current holdings (post-plan view comes from wheel_activity below)
        state           = load_state()
        wheel_holdings  = state.get("wheel_holdings", [])

        result = {
            "positions":          positions,
            "raw_targets":        csp.get("raw_targets", []),
            "total_premium":      total_premium,
            "total_capital":      total_capital,
            "blended_yield":      round(total_premium / total_capital * 100 if total_capital else 0, 3),
            # Combined CSP + CC top-line (what the summary cards / Discord show):
            "combined_capital":   round(combined_capital, 2),
            "combined_premium":   round(combined_premium, 2),
            "combined_yield":     round(combined_premium / combined_capital * 100 if combined_capital else 0, 3),
            "wheel_cc_capital":   cc_capital,
            "budget":               csp.get("effective_budget", 0),
            # Display top-line for the Capital Allocation waterfall. Use the real
            # net liq (account_summary[1]) — NOT account_summary[0], which is
            # min(BuyingPower, NetLiq) and on cash/Roth accounts resolves to
            # buying power, breaking the "net liq − reserved = available" math.
            "total_budget":         (account_summary[1] if account_summary else initial_fund_budget),
            "initial_fund_budget":  initial_fund_budget,
            "compound_enabled":     csp.get("compound_enabled", compound_enabled),
            "cash_account":         csp.get("cash_account", False),
            "buying_power":         csp.get("buying_power"),
            "reserved_capital":     wheel.get("reserved_capital", 0.0),
            "active_wheel_count":   wheel.get("active_wheel_count", 0),
            "wheel_holdings":       wheel_holdings,
            # Preview of the Monday wheel decisions (the part that used to be invisible):
            "wheel_plan":           wheel.get("wheel_activity", []),
            "wheel_freed_capital":  wheel.get("freed_capital", 0.0),
            "wheel_cc_premium":     wheel.get("cc_premium", 0.0),
            "wheel_shares_sold_pnl": wheel.get("shares_sold_pnl", 0.0),
            # Recovery reconciliation — positions already open in IBKR that a re-run skips:
            "already_open_put_tickers": csp.get("already_open_put_tickers", []),
            "target_fills":         csp.get("target_fills", 0),
            "num_positions":        csp.get("num_positions") or settings.get("num_positions", 5),
            # Cash sweep decision for this plan (buy / skip + reason), or None when off:
            "cash_park":            cash_park_eval,
            # YRVI-MT 🚢 week (gates + candidate count), or None when the trend filter is off:
            "trend":                _trend_summary(outcome.get("trend")),
            "skipped":              outcome.get("skipped"),
            "dry_run":              True,
            "run_at":               datetime.now(PST).isoformat(),
        }
        _save_last_screener(result, settings.get("trading_mode", "paper"))
        return result
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/live-ready")
def get_live_ready():
    return _live_ready()

def _trend_summary(week: dict | None) -> dict | None:
    """The YRVI-MT week for the UI: gates and candidate count, without the raw
    snapshot payload (this rides on payloads that are polled and cached)."""
    if not week:
        return None
    keep = ("ok", "status", "reasons", "observation_date", "entry_date", "expiry",
            "csp_gate", "park_gate", "calls_only")
    return {**{k: week.get(k) for k in keep}, "candidates": len(week.get("rows") or [])}


@app.get("/api/trend")
def get_trend():
    """YRVI-MT 🚢 week as the website froze it: gates, dates, candidate count, and
    whether a live run today could trade on it. Display only."""
    import trend
    week = trend.peek()
    return {**(_trend_summary(week) or {}), "tradeable": week.get("tradeable", False),
            "active": trend.active(load_settings())}


@app.get("/api/settings")
def get_settings_endpoint():
    return load_settings()


@app.get("/api/tracks")
def get_tracks():
    """Track definitions plus the one currently in effect.

    The definitions (which settings a track pins, and to what) are served from
    here rather than duplicated in the frontend — two copies of this table is
    precisely how the badge would start disagreeing with the box. The Settings
    page re-runs the match against its unsaved edits to preview the selection;
    the authoritative answer is always this `active`, recomputed from disk.
    """
    return {"tracks": all_tracks(), "active": resolve_track(load_settings())}

class SettingsUpdate(BaseModel):
    fund_budget:              Optional[float] = None
    goal_pct:                 Optional[float] = None
    num_positions:            Optional[int]   = None
    positions_per_50k:        Optional[bool]  = None
    max_position_size:        Optional[float] = None
    max_delta:                Optional[float] = None
    min_buffer_pct:           Optional[float] = None
    earnings_filter_days:              Optional[int]   = None
    wheel_cc_ignore_earnings_filter:   Optional[bool]  = None
    wheel_retention_market_cap_min:    Optional[float] = None
    wheel_sell_when_cc_below_assigned: Optional[bool]  = None
    csp_only_mode:                     Optional[bool]  = None
    option_tenor:                      Optional[Literal["weekly", "monthly"]] = None
    vix_stress_enabled:                Optional[bool]  = None
    vix_stress_level:                  Optional[float] = None
    vix_stress_delta:                  Optional[float] = None
    trend_filter_enabled:              Optional[bool]  = None
    wheel_cover_all_shares:            Optional[bool]  = None
    wheel_allow_add_to_position:       Optional[bool]  = None
    wheel_stop_loss_enabled:           Optional[bool]  = None
    stop_loss_pct:                     Optional[float] = None
    excluded_tickers:                  Optional[list[str]] = None
    compound_enabled:                  Optional[bool]  = None
    cash_account:                      Optional[bool]  = None
    trader_max_delta:         Optional[float] = None
    max_spread_pct:           Optional[float] = None
    min_bid_yield_pct:        Optional[float] = None
    max_spread_hard_cap:      Optional[float] = None
    min_oi_notional:          Optional[float] = None
    min_oi_floor:             Optional[int]   = None
    min_oi_order_multiple:    Optional[float] = None
    dry_run:                 Optional[bool]  = None
    ibkr_port:                Optional[int]   = None
    discord_webhook_enabled:       Optional[bool]  = None
    trading_mode:                  Optional[str]   = None
    execution_time:                Optional[str]   = None
    auto_restart_time:             Optional[str]   = None
    auto_restart_suppress_mins:    Optional[int]   = None
    auto_update_enabled:           Optional[bool]  = None
    show_verse_of_the_day:         Optional[bool]  = None
    cash_park_enabled:             Optional[bool]  = None
    cash_park_instrument:          Optional[str]   = None
    cash_park_include_premiums:    Optional[bool]  = None
    csp_topup_enabled:             Optional[bool]  = None

@app.post("/api/settings")
def update_settings(body: SettingsUpdate):
    current = load_settings()
    updates = {k: v for k, v in body.dict().items() if v is not None}
    if "excluded_tickers" in updates:
        updates["excluded_tickers"] = sorted({
            t.strip().upper() for t in updates["excluded_tickers"] if t and t.strip()
        })
    current.update(updates)
    save_settings(current)
    return current


class ExcludeToggle(BaseModel):
    ticker:   str
    excluded: bool

@app.post("/api/excluded-tickers")
def toggle_excluded(body: ExcludeToggle):
    """Add/remove a single ticker from the wheel-exclusion list — backs the
    per-holding checkbox on the dashboard. Excluded tickers get no new CSPs, no
    covered calls, are never sold, and are never adopted into wheel_holdings."""
    s   = load_settings()
    cur = {t.strip().upper() for t in s.get("excluded_tickers", []) if t and t.strip()}
    sym = body.ticker.strip().upper()
    if not sym:
        raise HTTPException(status_code=400, detail="ticker is required")
    if body.excluded:
        cur.add(sym)
    else:
        cur.discard(sym)
    s["excluded_tickers"] = sorted(cur)
    save_settings(s)
    return {"excluded_tickers": s["excluded_tickers"]}

# NOTE: the /api/holding-tranches editor was removed when cost basis moved to
# IBKR avgCost as the source of truth (closed issue #68). A user-set cost basis
# would just be overwritten by the broker's avgCost on the next detection/wheel
# check, so hand-editing tranches no longer has any effect. `tranches` remains a
# read-only assignment-history breadcrumb written by wheel_manager.

@app.get("/api/settings/timezone")
def get_timezone():
    return {"timezone": load_settings().get("timezone") or "America/Los_Angeles"}

class TimezoneUpdate(BaseModel):
    timezone: str

@app.post("/api/settings/timezone")
def set_timezone(body: TimezoneUpdate):
    tz = (body.timezone or "").strip()
    if not tz:
        raise HTTPException(status_code=400, detail="timezone is required")
    try:
        ZoneInfo(tz)
    except ZoneInfoNotFoundError:
        raise HTTPException(status_code=400, detail=f"Invalid IANA timezone: {tz}")
    current = load_settings()
    current["timezone"] = tz
    save_settings(current)
    return {"timezone": tz}

class GatewayRestartTimeBody(BaseModel):
    auto_restart_time: str

def _restart_gateway_background(time_str: str) -> None:
    """Restart ib_gateway in a background thread — takes 30-60s."""
    try:
        subprocess.run(
            ["docker", "restart", "ib_gateway"],
            capture_output=True, text=True, timeout=120,
        )
        print(f"[api/gateway-restart] restarted with AUTO_RESTART_TIME={time_str}")
    except Exception as e:
        print(f"[api/gateway-restart] error: {e}")


@app.post("/api/gateway/patch-restart-time")
def patch_gateway_restart_time(body: GatewayRestartTimeBody):
    """Write the new restart time to the shared volume and restart ib_gateway.
    The entrypoint reads /data/gw_auto_restart_time and exports it as
    AUTO_RESTART_TIME before the base image starts, so the change is permanent
    across container restarts without editing .env.compose."""
    time_str = body.auto_restart_time.strip()

    # Write override file to shared volume — entrypoint reads this on every startup
    override_path = Path("/data/gw_auto_restart_time")
    try:
        override_path.write_text(time_str)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to write override file: {e}")

    # Restart gateway in background — returns immediately, restart takes ~30-60s
    threading.Thread(target=_restart_gateway_background, args=(time_str,), daemon=True).start()

    return {"restarting": True, "auto_restart_time": time_str}


class SecretValueRequest(BaseModel):
    value: str

@app.get("/api/secrets/status")
def secrets_status():
    import requests as req
    try:
        r = req.get(f"{SECRETS_SERVICE_URL}/secrets/status", timeout=3)
        r.raise_for_status()
        return r.json()
    except Exception:
        return {"complete": False, "error": "secrets container unreachable", "secrets": {}}

@app.get("/api/secrets/{name}")
def get_secret_endpoint(name: str):
    import requests as req
    try:
        r = req.get(f"{SECRETS_SERVICE_URL}/secret/{name}", timeout=3)
    except Exception:
        raise HTTPException(status_code=503, detail="secrets container unreachable")
    if r.status_code == 404:
        raise HTTPException(status_code=404, detail="secret not found")
    r.raise_for_status()
    return r.json()

@app.post("/api/secrets/{name}")
def set_secret_endpoint(name: str, body: SecretValueRequest):
    import requests as req
    try:
        r = req.post(f"{SECRETS_SERVICE_URL}/secret/{name}", json={"value": body.value}, timeout=3)
    except Exception:
        raise HTTPException(status_code=503, detail="secrets container unreachable")
    if r.status_code == 404:
        raise HTTPException(status_code=404, detail="unknown secret")
    r.raise_for_status()
    return {"success": True}

class TradingModeRequest(BaseModel):
    mode: str
    confirmation: str

@app.post("/api/trading-mode")
def set_trading_mode(body: TradingModeRequest, background_tasks: BackgroundTasks):
    if body.confirmation != "CONFIRM":
        raise HTTPException(status_code=400, detail="confirmation must be exactly 'CONFIRM'")
    if body.mode not in ("paper", "live"):
        raise HTTPException(status_code=400, detail="mode must be 'paper' or 'live'")

    if body.mode == "live":
        ready = _live_ready()
        if not ready["ready"]:
            missing_str = ", ".join(ready["missing"])
            raise HTTPException(
                status_code=400,
                detail=f"Live credentials not configured. Add these in the Secrets page: {missing_str}",
            )

    current = load_settings()
    current["trading_mode"] = body.mode
    ibkr_port = 4003 if body.mode == "live" else 4004
    current["ibkr_port"]    = ibkr_port

    # Write trading mode to shared volume so ib_gateway entrypoint picks it up on restart.
    gw_mode_file = Path("/data/gw_trading_mode")
    try:
        gw_mode_file.write_text(body.mode)
    except Exception as e:
        print(f"[api/trading-mode] failed to write gw_trading_mode: {e}")

    # Keep .env.compose in sync so a plain `docker compose up` (no entrypoint
    # re-derivation, e.g. before /data/gw_trading_mode exists) still lands on the
    # right port. When containerized this must target the bind-mounted host file
    # at /host_repo/.env.compose — BASE_DIR is /app inside the container, so
    # writing there only touches the ephemeral copy and the host file goes stale.
    host_env_file = Path("/host_repo/.env.compose")
    env_file = host_env_file if host_env_file.exists() else BASE_DIR / ".env.compose"
    try:
        if env_file.exists():
            # Only the TRADING_MODE seed. IBKR_PORT is no longer carried in this
            # file — it is derived from the mode by the entrypoint and again by
            # config.py — so rewriting it here matched nothing on a current file
            # and, on an older one, kept a value nothing reads while the log line
            # claimed an update that had no effect.
            lines = env_file.read_text().splitlines()
            updated = [f"TRADING_MODE={body.mode}" if line.startswith("TRADING_MODE=")
                       else line
                       for line in lines]
            env_file.write_text("\n".join(updated) + "\n")
            print(f"[api/trading-mode] updated .env.compose: TRADING_MODE={body.mode} "
                  f"(IBKR_PORT={ibkr_port} is derived, not stored)")
    except Exception as e:
        print(f"[api/trading-mode] failed to update .env.compose: {e}")

    if body.mode == "live":
        current["account"] = get_secret("account_live")
    else:
        current["account"] = get_secret("account_paper")

    _restart_ibgateway()

    # Restart scheduler too so it re-reads /data/gw_trading_mode and re-derives
    # IBKR_PORT — otherwise it keeps trading on the previous mode's port.
    _restart_scheduler()

    # Restart the api as well: like the scheduler it caches IBKR_PORT from its
    # env at import (config.py), so without this it keeps dialing the previous
    # mode's port (e.g. screener "Run Now" hitting 4004 after switching to live).
    # Deferred to a BackgroundTask so the response below reaches the client first.
    background_tasks.add_task(_restart_api_self)

    save_settings(current)

    # Bust cache so next /api/status re-checks IBKR
    _ibkr_cache["data"] = None
    _ibkr_cache["ts"]   = 0.0

    try:
        webhook_url = _read_secret_or_env("discord_webhook_url", "DISCORD_WEBHOOK_URL")
        if webhook_url and current.get("discord_webhook_enabled", True):
            import requests as req
            req.post(webhook_url, json={
                "content": f"⚠️ YRVI trading mode switched to **{body.mode.upper()}** via web dashboard"
            }, timeout=5)
    except Exception:
        pass

    return {"success": True, "trading_mode": body.mode, "ibkr_port": current["ibkr_port"]}

@app.get("/api/trade-history")
def get_trade_history():
    state = load_state()
    ytd = load_ytd()
    settings = load_settings()

    initial_fund_budget = settings.get("fund_budget", 250_000)
    compound_enabled    = settings.get("compound_enabled", True)
    if compound_enabled:
        cached  = _ibkr_cache.get("data")
        net_liq = cached.get("account_value") if cached else None
        budget  = net_liq or initial_fund_budget
    else:
        budget = initial_fund_budget

    positions = state.get("positions", [])
    executions = state.get("executions", [])
    pos_map = {p["ticker"]: p for p in positions}

    enriched = []
    for ex in executions:
        t = ex.get("ticker", "")
        pos = pos_map.get(t, {})
        enriched.append({
            **ex,
            "screener_premium": pos.get("premium"),
            "strike":           pos.get("strike"),
            "buffer_pct":       pos.get("buffer_pct"),
            "delta":            pos.get("delta"),
            "capital_used":     pos.get("capital_used"),
        })

    weekly_summaries = [
        {**w,
         "premium_collected": w.get("premium_collected", w.get("realized", 0)),
         "shares_sold_pnl":   w.get("shares_sold_pnl", 0),
         "total_realized":    w.get("total_realized", w.get("realized", 0)),
         "yield_pct": round(
             w.get("premium_collected", w.get("realized", 0)) / budget * 100, 3
         ) if budget else w.get("yield_pct", 0)}
        for w in ytd.get("weeks", [])
    ]

    return {
        "current_week": {
            "run_date":       state.get("run_date"),
            "executions":     enriched,
            "weekly_pnl":     state.get("weekly_pnl", {}),
            "wheel_activity": state.get("monday_context", {}).get("wheel_activity", []),
        },
        "weekly_summaries": weekly_summaries,
        "total_premium":    ytd.get("total_premium", 0),
    }

@app.get("/api/version")
def get_version():
    version_file = BASE_DIR / "VERSION"
    version = version_file.read_text().strip() if version_file.exists() else "unknown"
    return {"version": version, "branch": "main"}

_GITHUB_VERSION_URL = (
    "https://raw.githubusercontent.com/controllinghand/"
    "you_rock_fund/main/VERSION"
)

# ── One-time post-upgrade notes ───────────────────────────────────────
# For releases needing a step the upgrade physically CANNOT do for itself: the
# build runs inside the api container, which has neither /Applications nor
# AppKit, so anything touching the host's installed app is out of reach.
# Keyed by the version that introduced the step; an upgrade crossing that
# version emits the note once. This exists because a CHANGELOG doesn't reach
# anyone — the friend boxes are standalone and Discord is the only channel.
# Keep entries rare: every one of these interrupts someone.
# 5.2.63's launcher-icon note lived here until v5.2.67 taught yrvi-launch.sh to
# install the icon itself on the next launch — an alert telling operators to run
# a script that already ran is worse than silence. Add an entry only for a step
# that genuinely cannot be automated.
UPGRADE_NOTES: dict[str, str] = {
    # 5.2.83 fixed setup_ibc.sh, which since v5.2.29 built the launcher from a
    # stale template pointing at the deleted yrvi_startup.command. That fixes
    # FRESH installs only — the broken bundle is in the host's /Applications (or
    # Desktop), which this container cannot reach, and v5.2.67's self-heal can't
    # help either: it lives in yrvi-launch.sh, which the broken bundle never
    # calls. Unautomatable by construction, hence a note.
    "5.2.83": (
        "🔧 **One-time fix — YRVI Startup launcher**\n"
        "If double-clicking **YRVI Startup** opens a Terminal saying "
        "`No such file or directory`, that's a bug in the original install "
        "(fixed in v5.2.83 for new installs, but your copy needs one manual step).\n\n"
        "In Terminal, run:\n"
        "```\ncd ~/you_rock_fund && bash scripts/install-startup-app.sh\n```\n"
        "Then delete any **YRVI Startup** on your Desktop, and drag the new one "
        "from **/Applications** into your Dock — drag the old Dock icon out first, "
        "the Dock won't refresh it in place.\n\n"
        "**Trading is unaffected** — the stack auto-starts on login either way. "
        "This only fixes the manual launcher."
    ),
}


def _version_tuple(v: str):
    """(5, 2, 63) from '5.2.63' / 'v5.2.63'; None if unparseable (e.g. 'unknown')."""
    try:
        return tuple(int(x) for x in v.strip().lstrip("v").split("."))
    except (ValueError, AttributeError):
        return None


def _notes_crossed(current: str, latest: str) -> list[str]:
    """Notes for versions in (current, latest] — the steps THIS upgrade newly needs.

    Half-open by design: a box already on 5.2.63 has had 5.2.63's note, but one
    jumping 5.2.62 → 5.2.65 still must get it.
    """
    cur, lat = _version_tuple(current), _version_tuple(latest)
    if cur is None or lat is None:
        return []
    return [
        note for ver, note in sorted(UPGRADE_NOTES.items(), key=lambda kv: _version_tuple(kv[0]) or ())
        if (v := _version_tuple(ver)) and cur < v <= lat
    ]

@app.get("/api/version/check")
def version_check():
    version_file = BASE_DIR / "VERSION"
    current = version_file.read_text().strip() if version_file.exists() else "unknown"
    try:
        import requests as req, time as _time
        r = req.get(_GITHUB_VERSION_URL, params={"_": int(_time.time())},
                    headers={"Cache-Control": "no-cache"}, timeout=5)
        r.raise_for_status()
        latest = r.text.strip()
        def parse(v): return [int(x) for x in v.lstrip('v').split('.')]
        up_to_date = parse(current) >= parse(latest)
        return {"current": current, "latest": latest, "up_to_date": up_to_date}
    except Exception:
        return {"current": current, "latest": None, "up_to_date": None, "error": "unavailable"}


@app.post("/api/version/upgrade")
def version_upgrade():
    version_file = BASE_DIR / "VERSION"
    current = version_file.read_text().strip() if version_file.exists() else "unknown"

    # Confirm there is actually an update to apply
    try:
        import requests as req, time as _time
        r = req.get(_GITHUB_VERSION_URL, params={"_": int(_time.time())},
                    headers={"Cache-Control": "no-cache"}, timeout=5)
        r.raise_for_status()
        latest = r.text.strip()
    except Exception:
        return {"success": False,
                "output": "Could not fetch latest version from GitHub — upgrade aborted"}

    if current == latest:
        return {"success": False,
                "output": f"Already up to date ({current}) — no upgrade needed"}

    # The upgrade rebuilds and restarts every container, the scheduler included —
    # mid-run that kills the trading sequence partway (an order half-placed, the
    # remaining slots never filled). Refuse until the run finishes. Covers the
    # dashboard Update button and the scheduler's auto-update, which both land here.
    running = _run_in_progress()
    if running:
        return {"success": False,
                "output": (f"Upgrade blocked — {running} is in progress. Updating "
                           f"restarts the containers and would kill it partway "
                           f"through. Try again once the run finishes.")}

    output_parts: list[str] = []

    # /host_repo is the live host filesystem (bind-mounted in docker-compose.yml).
    # git pull must run there — the container's /app is a baked snapshot with no .git.
    host_repo = Path("/host_repo")
    if not (host_repo / ".git").exists():
        return {"success": False,
                "output": (
                    "Upgrade requires the host repo to be mounted at /host_repo.\n"
                    "Run manually from a terminal:\n"
                    "  git pull origin main\n"
                    "  bash scripts/yrvi-build.sh all --paper"
                )}

    # ── Step 1: git pull ──────────────────────────────────────
    # Use the HTTPS URL directly — the container has no SSH keys or agent,
    # so pulling via "origin" (which may be an SSH remote) would fail.
    _GIT_HTTPS = "https://github.com/controllinghand/you_rock_fund.git"

    # git 2.35.2+ refuses to operate on a repo whose files are owned by a
    # different user than the one running git ("detected dubious ownership").
    # /host_repo is bind-mounted and owned by the host user, not the container's
    # git user, so mark it safe. safe.directory is only honored from global/system
    # config (git ignores it from -c / the command line), so it must be written
    # to the global gitconfig before any git command touches the repo.
    _git_env = {**os.environ, "HOME": os.environ.get("HOME", "/root")}
    subprocess.run(
        ["git", "config", "--global", "--replace-all", "safe.directory", str(host_repo)],
        capture_output=True, env=_git_env,
    )

    # Discard any local modifications to tracked files (e.g. VERSION) so the
    # pull never aborts with "your local changes would be overwritten".
    subprocess.run(
        ["git", "checkout", "--", "."],
        capture_output=True, cwd=str(host_repo), env=_git_env,
    )

    try:
        pull = subprocess.run(
            ["git", "pull", _GIT_HTTPS, "main"],
            capture_output=True, text=True, timeout=60,
            cwd=str(host_repo), env=_git_env,
        )
        output_parts.append(
            f"$ git pull {_GIT_HTTPS} main\n{(pull.stdout + pull.stderr).strip()}"
        )
        if pull.returncode != 0:
            return {"success": False, "output": "\n\n".join(output_parts)}
    except subprocess.TimeoutExpired:
        return {"success": False, "output": "git pull timed out after 60s — upgrade aborted"}
    except Exception as e:
        return {"success": False, "output": f"git pull failed: {e}"}

    # ── Post-upgrade notes ────────────────────────────────────
    # Emitted HERE — after the pull, before the build — on purpose. These notes
    # describe host-side steps that depend only on the pulled files being on
    # disk, so they're already actionable and stay valid even if the build below
    # fails. Emitting before Popen also means the alert is safely written before
    # the build restarts this very container.
    for _note in _notes_crossed(current, latest):
        try:
            _send_discord_alert(f"{_note}\n(upgrade {current} → {latest})")
        except Exception as e:
            logger.warning(f"post-upgrade note failed to send: {e}")

    # ── Step 2: yrvi-build.sh all --paper ────────────────────
    # Run from /host_repo so docker compose sends updated host files as the
    # build context. Launched via Popen (non-blocking) so this response returns
    # before yrvi-build.sh rebuilds and restarts the containers (including this one).
    build_script = host_repo / "scripts" / "yrvi-build.sh"
    if not build_script.exists():
        output_parts.append(
            "scripts/yrvi-build.sh not found — run manually from terminal"
        )
        return {"success": False, "output": "\n\n".join(output_parts)}

    upgrade_log = Path("/data/upgrade.log")
    upgrade_result = Path("/data/upgrade_result.json")
    try:
        upgrade_log.write_text("")  # clear any previous run
        # Clear the previous run's failed_services too — otherwise a poll mid-build
        # would read the prior run's result until this run finishes and overwrites it.
        upgrade_result.write_text("")
        log_fh = open(upgrade_log, "w")
        _mode_flag = "--live" if load_settings().get("trading_mode") == "live" else "--paper"
        _env = os.environ.copy()
        if _mode_flag == "--live":
            _env["YRVI_ENV"] = "live"
        subprocess.Popen(
            ["bash", str(build_script), "all", _mode_flag],
            cwd=str(host_repo),
            stdout=log_fh,
            stderr=log_fh,
            start_new_session=True,
            env=_env,
        )
        log_fh.close()  # parent closes; child retains its own fd copy
        output_parts.append(f"$ bash scripts/yrvi-build.sh all {_mode_flag}\n(launched)")
        return {"success": True, "output": "\n\n".join(output_parts)}
    except Exception as e:
        output_parts.append(
            f"Failed to launch yrvi-build.sh: {e}\nRun manually from terminal."
        )
        return {"success": False, "output": "\n\n".join(output_parts)}


@app.get("/api/upgrade/log")
def upgrade_log_read():
    import re
    import time as _time
    log = Path("/data/upgrade.log")
    if not log.exists():
        return {"content": "", "failed_services": [], "slow": False}
    raw = log.read_text(errors="replace")
    clean = re.sub(r'\x1b\[[0-9;]*[mGKHFABCDJsur]', '', raw)

    # Authoritative failure signal — written by yrvi-build.sh's "all" path once
    # builds run per-service. A clean upgrade can still have api succeed while
    # web/scheduler silently stay stale; the dashboard must check this rather
    # than only api's own /api/version/check before declaring "done".
    failed_services = []
    result_file = Path("/data/upgrade_result.json")
    if result_file.exists():
        try:
            failed_services = json.loads(result_file.read_text()).get("failed_services", [])
        except Exception:
            pass

    # Soft, informational-only notice — NOT a failure signal. Threshold is 240s
    # (not the original 90s) because a legitimate npm install/vite build on a
    # slow/resource-constrained box can run several minutes with no stdout; a
    # short threshold would false-positive on exactly the hardware this targets.
    slow = (_time.time() - log.stat().st_mtime) > 240

    return {"content": clean, "failed_services": failed_services, "slow": slow}


@app.get("/api/health")
def health_check():
    """Liveness probe used by Docker healthcheck — always 200 while the process is alive."""
    return {"status": "ok"}

@app.post("/api/discord-test")
def test_discord():
    webhook_url = _read_secret_or_env("discord_webhook_url", "DISCORD_WEBHOOK_URL")
    if not webhook_url:
        raise HTTPException(status_code=400, detail="Discord webhook not configured — add URL to docker/secrets/discord_webhook_url")
    try:
        import requests as req
        r = req.post(webhook_url, json={"content": "🔔 YRVI Dashboard — test notification"}, timeout=5)
        r.raise_for_status()
        return {"success": True}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# In-memory run status — shared between manual_run thread and /api/run-status
_run_status: dict = {
    "executing":      False,
    "started_at":     None,
    "result":         None,
    "error":          None,
    "current_ticker": None,
    "current_stage":  None,
    "ticker_results": [],
}


# A scheduled run rewrites /data/run_progress.json at every phase and ticker, and
# no single step goes this long without an update (the longest is a gateway retry:
# ~4 min). A feed still "executing" past this is a run whose process died — the
# scheduler clears that at boot, but this also covers the window before it reboots
# (and boxes still on a pre-v5.2.141 scheduler).
_RUN_PROGRESS_STALE_SEC = 60 * 60


def _scheduled_run_progress() -> dict | None:
    """The scheduler's live progress feed, or None when no scheduled run is live."""
    progress_file = Path("/data/run_progress.json")
    try:
        if not progress_file.exists():
            return None
        if time.time() - progress_file.stat().st_mtime > _RUN_PROGRESS_STALE_SEC:
            return None
        sched = json.loads(progress_file.read_text())
        return sched if sched.get("executing") else None
    except Exception:
        return None


def _run_in_progress() -> str | None:
    """Describe the trading run in progress (manual or scheduled), else None."""
    if _run_status.get("executing"):
        where = _run_status.get("current_ticker")
        return f"a manual run{f' (working on {where})' if where else ''}"
    sched = _scheduled_run_progress()
    if sched:
        where = sched.get("current_ticker") or sched.get("current_phase")
        return f"the scheduled Monday run{f' (working on {where})' if where else ''}"
    return None


@app.get("/api/run-status")
def get_run_status():
    """Poll this to check if a manual or scheduled run is in progress or just completed."""
    # If manual run is active, it owns the status
    if _run_status.get("executing"):
        return _run_status
    # Check if scheduler wrote a progress file (scheduled run)
    sched = _scheduled_run_progress()
    if sched:
        return {**_run_status, **sched, "source": "scheduler"}
    return _run_status


@app.post("/api/manual-run")
def manual_run():
    """Trigger a CSP pipeline run immediately, outside the normal schedule."""
    import threading

    if _run_status["executing"]:
        raise HTTPException(status_code=409, detail="A run is already in progress")

    def _run():
        _run_status.update({"executing": True, "started_at": datetime.now().isoformat(),
                            "result": None, "error": None, "ticker_results": [],
                            "current_ticker": None, "current_stage": None})
        try:
            import importlib, sys
            for mod in ["config", "screener", "position_sizer", "trader",
                        "wheel_manager", "monday_runner"]:
                if mod in sys.modules:
                    importlib.reload(sys.modules[mod])
            from monday_runner import run_monday

            _ticker_results = []

            def _progress(ticker=None, stage=None, result=None):
                if result:
                    _ticker_results.append(result)
                _run_status["current_ticker"] = ticker
                _run_status["current_stage"]  = stage
                _run_status["ticker_results"] = list(_ticker_results)

            # Heads-up to Discord (+ in-app bell) that a manual run was triggered,
            # so the feed shows it distinctly from the scheduled Monday job.
            _send_discord_alert("🔧 Manual run started — wheel check + CSP pipeline")

            # Full Monday sequence, live: wheel check (sell shares / write CCs) then CSPs.
            # manual=True tags the weekly-results post as a manual Run Now.
            outcome = run_monday(dry_run=False, progress_callback=_progress, manual=True)
            _run_status["current_ticker"] = None
            _run_status["current_stage"]  = None

            wheel = outcome.get("wheel", {})
            csp   = outcome.get("csp", {})
            # The cash sweep is the last thing a Monday run does, and until v5.2.129
            # it was the one outcome the finished-run banner never mentioned: a run
            # that parked $7,465 in QQQ still reported only "0 CSP fill(s)". Pass a
            # compact summary — the eval's own message is already human-readable, and
            # this payload is polled every 5s, so the whole dict does not belong here.
            park  = outcome.get("cash_park") or {}
            _run_status.update({
                "executing": False,
                "result": {
                    "fills":         csp.get("fills", 0),
                    "premium":       csp.get("csp_premium", 0),
                    "cc_premium":    wheel.get("cc_premium", 0),
                    "freed_capital": wheel.get("freed_capital", 0),
                    "cash_park":     {"status":     park.get("status"),
                                      "instrument": park.get("instrument"),
                                      "message":    park.get("message")} if park else None,
                    "trend":         _trend_summary(outcome.get("trend")),
                    "skipped":       outcome.get("skipped"),
                    "completed":     datetime.now().isoformat(),
                }
            })

            # Concise completion summary (separate from the full weekly-results embed).
            _send_discord_alert(
                f"✅ Manual run finished — {csp.get('fills', 0)} new CSP fill(s), "
                f"${csp.get('csp_premium', 0):,.0f} premium · "
                f"CC ${wheel.get('cc_premium', 0):,.0f} · "
                f"freed ${wheel.get('freed_capital', 0):,.0f}"
            )
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(f"Manual run failed: {e}", exc_info=True)
            _run_status.update({"executing": False, "error": str(e), "result": None})
            _send_discord_alert(f"❌ Manual run failed — {e}")

    threading.Thread(target=_run, daemon=True).start()
    return {"success": True, "message": "Monday sequence started (wheel check + CSP pipeline)"}


@app.post("/api/test-run")
def test_run():
    """Trigger a DRY RUN of the CSP pipeline — no real orders placed. For testing status UI."""
    import threading

    if _run_status["executing"]:
        raise HTTPException(status_code=409, detail="A run is already in progress")

    def _run():
        _run_status.update({"executing": True, "started_at": datetime.now().isoformat(),
                            "result": None, "error": None, "ticker_results": [],
                            "current_ticker": None, "current_stage": None})
        try:
            import importlib, sys
            for mod in ["config", "screener", "position_sizer", "trader"]:
                if mod in sys.modules:
                    importlib.reload(sys.modules[mod])
            from screener import get_top_targets
            from position_sizer import size_all
            from trader import execute_positions

            settings    = load_settings()
            n           = settings.get("num_positions", 5)
            all_targets = get_top_targets(None)  # full pool → dry preview matches live fallback depth
            positions   = size_all(all_targets[:n])
            _ticker_results = []

            def _progress(ticker=None, stage=None, result=None):
                if result:
                    _ticker_results.append(result)
                _run_status["current_ticker"] = ticker
                _run_status["current_stage"]  = stage
                _run_status["ticker_results"] = list(_ticker_results)

            # Force dry_run explicitly — this endpoint always simulates, regardless
            # of the Settings toggle. (The old os.environ["DRY_RUN"] dance was dead
            # code: execute_positions reads the toggle from settings.json, not env.)
            execute_positions(positions, extra_targets=all_targets,
                              status_callback=_progress, dry_run=True)
            _run_status["current_ticker"] = None
            _run_status["current_stage"]  = None

            filled = [r for r in _ticker_results if r.get("status") in ("filled", "partial_fill", "dry_run")]
            _run_status.update({"executing": False,
                                "result": {"fills": len(filled), "premium": 0, "completed": datetime.now().isoformat(), "dry_run": True}})
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(f"Test run failed: {e}", exc_info=True)
            _run_status.update({"executing": False, "error": str(e), "result": None})

    threading.Thread(target=_run, daemon=True).start()
    return {"success": True, "message": "Dry run started — no real orders will be placed"}


@app.post("/api/feedback")
def submit_feedback(body: FeedbackRequest):
    if not body.message.strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty")

    settings = load_settings()
    version_file = BASE_DIR / "VERSION"
    version = version_file.read_text().strip() if version_file.exists() else "unknown"
    mode = settings.get("trading_mode", "paper").capitalize()
    now_str = datetime.now(PST).strftime("%Y-%m-%d %-I:%M %p %Z")

    # Identify sender: paper username → live username → paper account ID → "Unknown"
    sender = (
        _read_secret_or_env("tws_userid_paper", "IBKR_USERNAME_PAPER")
        or _read_secret_or_env("tws_userid_live", "IBKR_USERNAME_LIVE")
        or _read_secret_or_env("account_paper", "IBKR_ACCOUNT_PAPER")
        or "Unknown"
    )

    import requests as req

    # Feedback ALWAYS goes through the club relay — there is deliberately no
    # per-box webhook override any more.
    #
    # v5.2.121 kept one, honoring a discord_feedback_webhook_url secret ahead of
    # the relay. That was a trap: before v5.2.4 every box had to paste the club
    # webhook into that secret by hand, so boxes from that era still hold the URL
    # that Discord deleted on 2026-09-19 — and the override took priority, so
    # they posted to the dead webhook and got a 404 while the working relay sat
    # unused. Observed on the dev box immediately after upgrading to v5.2.121.
    # An override that silently bypasses the fix on an unknown number of boxes is
    # worth more than the feature it enabled, which nothing ever used: the secret
    # only ever held the club's own webhook. The stale secret is simply ignored
    # now, so upgrading is enough to fix a box.
    #
    # The relay also does the Discord formatting, so how feedback LOOKS in the
    # channel can change without shipping a new version to every box.
    secret = _read_secret_or_env("render_secret", "RENDER_SECRET")
    if not secret:
        raise HTTPException(
            status_code=503,
            detail="Render Screener API Secret is missing — add it in Secrets, or post in the You Rock Club Discord.",
        )

    # The relay runs on Render's free tier and spins down after ~15 min idle, so
    # a feedback post almost always hits a cold instance. Warm it on the cheap
    # health route first (same trick as screener.py) so a 30–60s boot doesn't eat
    # the POST's timeout and surface to the operator as a failure.
    try:
        req.get(FEEDBACK_RELAY_URL.rsplit("/api/", 1)[0] + "/health", timeout=30)
    except Exception:
        pass  # best-effort warm-up; the POST below is the real attempt

    try:
        r = req.post(
            FEEDBACK_RELAY_URL,
            json={
                "secret":  secret,
                "type":    body.type,
                "message": body.message.strip(),
                "sender":  sender,
                "version": version,
                "mode":    mode,
                "sent_at": now_str,
            },
            headers=request_headers(),
            timeout=30,
        )
        r.raise_for_status()
        return {"success": True}
    except Exception as e:
        # Fail soft: leave the operator a way to get the message to us anyway.
        detail = "Couldn't reach the feedback service — please post it in the You Rock Club Discord instead."
        status = getattr(getattr(e, "response", None), "status_code", None)
        if status == 429:
            detail = "Too many messages from this box — try again in a few minutes."
        elif status == 401:
            detail = "Feedback rejected — check the Render Screener API Secret in Secrets."
        elif status == 400:
            # The relay validates type/message too; its complaint is safe to show.
            try:
                detail = e.response.json().get("error") or detail  # type: ignore[attr-defined]
            except Exception:
                pass
        logger.warning(f"Feedback relay post failed: {e}")
        raise HTTPException(status_code=502, detail=detail)


@app.post("/api/ytd/weeks")
def upsert_ytd_week(body: YtdWeekRequest):
    """Add or update a single week in ytd_tracker.json."""
    from reconciler import _load_existing_weeks, _finalize_ytd
    import re
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", body.week_start):
        raise HTTPException(status_code=400, detail="week_start must be YYYY-MM-DD")
    weeks = _load_existing_weeks()
    weeks[body.week_start] = {
        "week_start":        body.week_start,
        "premium_collected": round(body.premium_collected, 2),
        "total_realized":    round(body.premium_collected, 2),
    }
    ytd = _finalize_ytd(weeks)
    YTD_FILE.write_text(json.dumps(ytd, indent=2))
    return {"committed": True, "weeks_total": ytd["weeks_traded"], "total_premium": ytd["total_premium"]}

@app.delete("/api/ytd/weeks/{week_start}")
def delete_ytd_week(week_start: str):
    """Remove a week from ytd_tracker.json by week_start (YYYY-MM-DD)."""
    from reconciler import _load_existing_weeks, _finalize_ytd
    weeks = _load_existing_weeks()
    if week_start not in weeks:
        raise HTTPException(status_code=404, detail="week not found")
    del weeks[week_start]
    ytd = _finalize_ytd(weeks)
    YTD_FILE.write_text(json.dumps(ytd, indent=2))
    return {"committed": True, "weeks_total": ytd["weeks_traded"], "total_premium": ytd["total_premium"]}

@app.post("/api/reconcile/commit")
def reconcile_commit(body: ReconcileCommitRequest):
    """Write a previously previewed weeks list into ytd_tracker.json without re-fetching."""
    from reconciler import _load_existing_weeks, _finalize_ytd
    if not body.weeks:
        raise HTTPException(status_code=400, detail="weeks list is empty")
    merged = _load_existing_weeks()
    for w in body.weeks:
        ws = w.get("week_start")
        if not ws:
            continue
        merged[ws] = {
            "week_start":        ws,
            "premium_collected": round(w.get("premium_collected", w.get("realized", 0)), 2),
            "total_realized":    round(w.get("total_realized", w.get("premium_collected", w.get("realized", 0))), 2),
        }
    ytd = _finalize_ytd(merged)
    YTD_FILE.write_text(json.dumps(ytd, indent=2))
    return {"committed": True, "weeks_found": len(body.weeks), "total_premium": ytd["total_premium"], "weeks": ytd["weeks"]}

@app.post("/api/reconcile/upload")
def reconcile_upload(body: ReconcileUploadRequest):
    """Parse a Flex XML string and preview or commit the ytd_tracker rebuild."""
    from reconciler import reconcile_from_xml
    if not body.xml or not body.xml.strip():
        raise HTTPException(status_code=400, detail="xml is required")
    try:
        result = reconcile_from_xml(
            body.xml,
            date_from=body.date_from,
            date_to=body.date_to,
            dry_run=body.dry_run,
        )
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))
    return result


@app.post("/api/reconcile/flex")
def reconcile_flex(body: ReconcileFlexRequest):
    """Fetch Flex XML from IBKR and preview or commit the ytd_tracker rebuild."""
    from reconciler import reconcile_from_flex_service
    token    = _read_secret_or_env("flex_token",    "IBKR_FLEX_TOKEN")
    query_id = _read_secret_or_env("flex_query_id", "IBKR_FLEX_QUERY_ID")
    if not token or not query_id:
        raise HTTPException(
            status_code=400,
            detail="flex_token and flex_query_id secrets must be set before using this feature",
        )
    try:
        result = reconcile_from_flex_service(
            token,
            query_id,
            date_from=body.date_from,
            date_to=body.date_to,
            dry_run=body.dry_run,
        )
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))
    return result
