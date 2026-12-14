import json
import logging
import asyncio
import os
import socket
import time
from datetime import datetime

from apscheduler.schedulers.blocking import BlockingScheduler
import log_setup
from config import NUM_POSITIONS, TOTAL_FUND_BUDGET, IBKR_HOST, IBKR_PORT, IBKR_CLIENT_ID, ACCOUNT, get_settings, MODE_LABEL
from secrets_client import get_secret
from market_calendar import is_first_trading_day_of_week, is_market_holiday, is_last_trading_day_of_week

log_setup.configure_root("scheduler_log.txt")
log = logging.getLogger(__name__)

STATE_FILE      = "state.json"
SETTINGS_FILE   = "settings.json"
HEARTBEAT_FILE  = "scheduler_heartbeat.json"

# Dead-man's switch for the api watchdog. The api container's watchdog is what
# self-heals a wedged gateway and pages on outages; if it goes silent (thread died,
# jammed on a hung docker call, or the api container is down) nothing else notices and
# the box can sit wedged for hours (2026-07-21). This scheduler — a separate container
# that stays up independently — watches the watchdog's heartbeat and pages Discord if
# it stops. Discord is the only reliable channel here: the in-app bell is served BY the
# api, which may be the very thing that's down.
_DATA_DIR                   = os.environ.get("YRVI_DATA_DIR", os.path.dirname(os.path.abspath(__file__)))
API_WATCHDOG_HEARTBEAT_FILE = os.path.join(_DATA_DIR, "watchdog_heartbeat.json")
TRADING_PAUSED_FILE         = os.path.join(_DATA_DIR, "trading_paused")
_WATCHDOG_STALE_MIN         = 15   # api watchdog cycles every 5 min; ~3 missed = trouble
_watchdog_silent_alerted    = False

# Operator-local time. This module resolved the setting correctly on its own,
# but api.py / monday_runner.py / discord_poster.py each hardcoded Pacific — so
# a non-Pacific operator got jobs that FIRED on their zone while every timestamp
# and Discord post was computed in Pacific. app_timezone is now the one resolver
# for all of them; the local name is kept so the call sites read unchanged.
from app_timezone import LOCAL_TZ as PST  # noqa: E402

# Grace marker for the dead-man's switch — set after PST resolves. Suppresses false
# alerts during the api's cold start (and after an upgrade / Restart All, both of which
# bounce this scheduler and reset this timer).
_scheduler_started = datetime.now(PST)


def _write_heartbeat():
    try:
        with open(HEARTBEAT_FILE, "w") as f:
            json.dump({"timestamp": datetime.now(PST).isoformat()}, f)
    except Exception:
        pass


# Live Monday-run progress feed, served by /api/run-status. Only the run itself
# flips it back to executing:false, so a scheduler killed mid-run (an Update
# clicked during the buy window, a crash, a host reboot) leaves it saying
# "Working on X" forever — see _clear_stale_run_progress.
RUN_PROGRESS_FILE = "/data/run_progress.json"


def _clear_stale_run_progress() -> None:
    """At scheduler boot, no run can be in progress in THIS process, so a feed
    still saying executing:true is a run that died with the previous process.
    Clear it (the dashboard otherwise shows the dead run indefinitely) and say
    so on Discord — the run stopped partway and the remaining slots need a
    Run Now. Best-effort; never blocks startup."""
    try:
        with open(RUN_PROGRESS_FILE) as f:
            prog = json.load(f)
    except Exception:
        return
    if not prog.get("executing"):
        return
    where = prog.get("current_ticker") or prog.get("current_phase") or "unknown step"
    stage = prog.get("current_stage")
    try:
        with open(RUN_PROGRESS_FILE, "w") as f:
            json.dump({**prog, "executing": False, "interrupted": True,
                       "interrupted_cleared": datetime.now(PST).isoformat()}, f)
    except Exception:
        pass
    log.warning(f"⚠️  Previous Monday run was interrupted at {where}"
                f"{f' ({stage})' if stage else ''} — cleared the stale progress feed")
    _discord_alert(
        f"⚠️ **YRVI** The scheduler restarted while the Monday run was still going "
        f"(stopped at **{where}**{f' — {stage}' if stage else ''}). The run did not "
        f"finish. Check IBKR for open orders, then use **Run Now** during market "
        f"hours to fill the remaining slots — it reconciles first, so existing "
        f"positions are counted."
    )


def _discord_alert(message: str) -> None:
    """Send a plain-text Discord alert. No-ops when webhook is not configured."""
    try:
        webhook_url = get_secret("discord_webhook_url", "DISCORD_WEBHOOK_URL")
        if not webhook_url:
            return
        import requests
        from pathlib import Path
        _vf = Path(__file__).parent / "VERSION"
        _v  = f"v{_vf.read_text().strip()}" if _vf.exists() else "?"
        _tag = f"`{_v} · {ACCOUNT}`" if ACCOUNT else f"`{_v}`"
        requests.post(webhook_url, json={"content": f"{message}\n{MODE_LABEL} · {_tag}"}, timeout=5)
    except Exception as e:
        log.warning(f"Discord alert failed: {e}")


def check_api_watchdog_heartbeat():
    """Dead-man's switch for the api watchdog (runs in THIS separate container).

    The api watchdog self-heals a wedged gateway and pages on outages. If it goes
    silent — thread died, jammed on a hung docker call, or the api container is down —
    nothing else would notice, and the box can sit wedged for hours (2026-07-21). This
    job pages Discord when the watchdog's heartbeat stops, then again when it resumes.
    Discord is deliberate: the in-app bell is served by the api, which may be down.
    """
    global _watchdog_silent_alerted
    now = datetime.now(PST)

    # Cold-start grace: give the api time to come up. Also covers upgrades / Restart
    # All, which bounce this scheduler and reset _scheduler_started.
    if (now - _scheduler_started).total_seconds() < _WATCHDOG_STALE_MIN * 60:
        return
    # Deliberate pause / full shutdown — the operator took the stack down on purpose.
    if os.path.exists(TRADING_PAUSED_FILE):
        return

    try:
        with open(API_WATCHDOG_HEARTBEAT_FILE) as f:
            ts = datetime.fromisoformat(json.load(f)["timestamp"])
        age_min = (now - ts).total_seconds() / 60
    except Exception:
        age_min = None   # missing/unreadable → treat as stale (watchdog never checked in)

    stale = age_min is None or age_min >= _WATCHDOG_STALE_MIN
    if stale and not _watchdog_silent_alerted:
        _watchdog_silent_alerted = True
        how = "has never checked in" if age_min is None else f"silent for {int(age_min)} min"
        _discord_alert(
            f"🚨 **YRVI** Gateway watchdog {how} — automatic gateway monitoring and "
            f"self-healing are DOWN. The box may be wedged with nothing to recover it.\n"
            f"🔧 **Fix:** relaunch YRVI from the dock icon, or reboot the machine."
        )
    elif not stale and _watchdog_silent_alerted:
        _watchdog_silent_alerted = False
        _discord_alert(
            "✅ **YRVI** Gateway watchdog is reporting again — monitoring and "
            "self-healing restored."
        )


def _fetch_account_summary(fallback: float) -> tuple[float, float]:
    """
    Fetch IBKR BuyingPower and NetLiquidation.
    Returns (buying_power, net_liq); falls back to (fallback, fallback) on any failure.
    BuyingPower already reflects all open positions (including manual trades outside the app),
    so it is the correct base budget for new CSPs.
    """
    try:
        from ib_insync import IB
        ib = IB()
        ib.connect(IBKR_HOST, IBKR_PORT, clientId=IBKR_CLIENT_ID, readonly=True)
        summary = ib.accountSummary(ACCOUNT)
        ib.disconnect()
        by_tag  = {v.tag: float(v.value) for v in summary if v.tag in ("BuyingPower", "NetLiquidation")}
        bp      = by_tag.get("BuyingPower")
        net_liq = by_tag.get("NetLiquidation")
        if bp and bp > 0 and net_liq and net_liq > 0:
            # Use the lesser of the two: for cash/Roth accounts BuyingPower < NetLiq (correct);
            # for margin/paper accounts BuyingPower is inflated (4x+), so NetLiq wins.
            effective = min(bp, net_liq)
            log.info(f"  💹 Compound mode: net_liq=${net_liq:,.0f}  buying_power=${bp:,.0f}  "
                     f"using=${effective:,.0f}")
            return effective, net_liq
        log.warning("  ⚠️  Account summary incomplete — using fund budget fallback")
    except Exception as e:
        log.warning(f"  ⚠️  Could not fetch account summary from IBKR ({e}) — using fund budget fallback")
    return fallback, fallback


def _fetch_net_liq(fallback: float) -> float:
    """Legacy wrapper — returns NetLiquidation only."""
    _, net_liq = _fetch_account_summary(fallback)
    return net_liq
    return fallback


def _ibkr_reachable() -> bool:
    """Quick TCP probe: returns True if the IB Gateway API port is accepting connections."""
    host = os.environ.get("IBKR_HOST", "127.0.0.1")
    port = int(os.environ.get("IBKR_PORT", "4004"))
    try:
        with socket.create_connection((host, port), timeout=5):
            return True
    except OSError:
        return False


# ── Monday-run retry after a mid-run gateway wedge ───────────────
# A gateway wedge mid-run is the one failure this fleet sees regularly, and until
# now it cost the ENTIRE week. 2026-09-14 is the worked example: the JVM hung at
# ~8h uptime, the watchdog full-restarted it, and that restart severed the
# in-flight run's socket inside wheel_manager's CRDO market-sell. The watchdog had
# the gateway serving again ~60s later — but nothing re-ran the pipeline, so two
# CCs were written, the share sale never happened, and the CSP half never ran at
# all: 0 of 5 slots, no weekly_pnl, no cash sweep.
#
# Nothing re-fired because there is no retry cron to fall back on. BOTH Monday
# jobs are day_of_week="mon,tue", which reads like one — but they are guarded by
# is_first_trading_day_of_week(), making Tuesday the HOLIDAY-Monday fallback. When
# Monday IS the first trading day, Tuesday's firing hits the guard and skips. The
# week simply went untraded until a human clicked Run Now.
#
# That Run Now is exactly what this retry automates, and it is safe for the same
# reason: re-running run_monday is idempotent against LIVE IBKR state — the
# reconcile re-reads positions, the recovery guard leaves holdings that already
# carry a short call alone, and target_fills subtracts CSPs already open. Proven
# end-to-end twice (2026-07-06 and again on 2026-09-14, which re-ran cleanly and
# placed only the one sale the wedge had cost).
MONDAY_RETRY_ATTEMPTS     = 2   # first run plus ONE retry — deliberately not a loop
MONDAY_RETRY_SETTLE_SEC   = 45  # let the watchdog's restart get underway before probing
MONDAY_RETRY_PROBE_TRIES  = 12  # 12 probes, 15s apart → ~3 min of patience for a relogin
MONDAY_RETRY_PROBE_GAP    = 15
MONDAY_RETRY_DEADLINE_MIN = 45  # never START a retry later than this after the run began


def _gateway_ready_for_retry() -> tuple[bool, str]:
    """Is it safe to re-run the Monday sequence after a connection failure?

    Two questions, and `_ibkr_reachable()` answers NEITHER.

    1. Is the gateway actually serving again? That helper is a bare TCP connect,
       and the signature failure on these boxes is that the port keeps accepting
       while the JVM is wedged: socat takes the outer connection and cannot
       forward it, so a client logs "Connected" and then times out at the API
       handshake. Only a real ib.connect() proves the gateway is answering, which
       is why this probe connects for real instead of reusing the port check.

    2. Is anything still IN FLIGHT? The idempotence argument for re-running holds
       for orders that FILLED — a filled sale shows up as a position change the
       reconcile reads, a filled CC is seen by the recovery guard. It does NOT
       hold for an order still WORKING: a share sale placed moments before the
       socket died has not moved the position yet, so a retry would size against
       stale shares and place a SECOND sale, selling stock we no longer own. A
       working order is therefore a hard stop, not something to wait out — the
       run is abandoned and a human is alerted.

    Read-only: connects, asks, disconnects. Places and cancels nothing.
    """
    from ib_insync import IB
    from config import IBKR_CLIENT_ID_RETRY_PROBE
    ib = IB()
    try:
        ib.connect(IBKR_HOST, IBKR_PORT, clientId=IBKR_CLIENT_ID_RETRY_PROBE,
                   timeout=15, readonly=True)
        # reqAllOpenOrders covers orders placed by OTHER client ids too — the
        # dead run's orders were placed on the wheel id, not this one.
        ib.reqAllOpenOrders()
        ib.sleep(2)
        working = [t for t in ib.openTrades()
                   if t.orderStatus.status not in
                   ("Filled", "Cancelled", "ApiCancelled", "Inactive")]
        if working:
            desc = ", ".join(
                f"{t.contract.symbol} {t.order.action} {t.order.totalQuantity}"
                f" ({t.orderStatus.status})" for t in working[:5])
            return False, f"{len(working)} order(s) still working at IBKR — {desc}"
        return True, "gateway answering the API handshake, no working orders"
    except Exception as e:
        return False, f"gateway not answering — {type(e).__name__}: {e}"
    finally:
        try:
            ib.disconnect()
        except Exception:
            pass


def _new_loop():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    return loop


def _load_settings() -> dict:
    try:
        with open(SETTINGS_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}

# Earliest allowed Monday execution. The wheel check runs 5 min before execution
# and MUST be both after the 6:30 AM PST open (to price CCs) and before the CSP
# pipeline (to free capital first). 7:00 puts the wheel check at 6:55 — ~25 min
# after open — which is safe on live AND on paper's 15-min-delayed feed. Anything
# earlier would run the wheel check at/pre-open with no greeks (no CCs written).
#
# KNOWN LIMITATION: this floor is a fixed hour in the OPERATOR's timezone, but
# the reason for it (the 06:30 open) is a fact in MARKET time. They coincide only
# while the operator is on Pacific. An operator on Eastern would get a 07:00 ET
# floor — 04:00 PT, three hours before the open, so the guarantee this constant
# exists to provide would not hold. Pre-existing: cron triggers have always been
# built on the configured timezone (see PST above), so the mismatch predates the
# app_timezone change. Fixing it means expressing the floor in market time and
# converting, which shifts real execution timing — deliberately not bundled into
# a timezone-plumbing change. Every current box is Pacific.
_MIN_EXEC_HOUR = 7
_MIN_EXEC_MIN  = 0

def _parse_exec_time(settings: dict) -> tuple:
    """Return (hour, minute) PST for configured Monday execution time, floored to
    the earliest safe time so the wheel check never lands at/before market open."""
    try:
        h, m = map(int, settings.get("execution_time", "10:00").split(":"))
    except Exception:
        return 10, 0
    if (h, m) < (_MIN_EXEC_HOUR, _MIN_EXEC_MIN):
        log.warning(f"⚠️  Configured execution_time {h:02d}:{m:02d} is earlier than the "
                    f"{_MIN_EXEC_HOUR:02d}:{_MIN_EXEC_MIN:02d} floor — the wheel check would run "
                    f"at/before market open with no option greeks. Using "
                    f"{_MIN_EXEC_HOUR:02d}:{_MIN_EXEC_MIN:02d} instead.")
        return _MIN_EXEC_HOUR, _MIN_EXEC_MIN
    return h, m

def _offset_time(hour: int, minute: int, delta_minutes: int) -> tuple:
    """Subtract delta_minutes from (hour, minute), return new (hour, minute)."""
    total = hour * 60 + minute - delta_minutes
    return total // 60, total % 60


def _load_state() -> dict:
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


# ── Saturday 6PM — screener preview ───────────────────────────

def run_screener_preview():
    loop = _new_loop()
    now  = datetime.now(PST)
    log.info("\n" + "=" * 65)
    log.info(f"📋 SATURDAY PREVIEW — {now.strftime('%A %Y-%m-%d %H:%M %Z')}")
    log.info("=" * 65)
    try:
        # Delegate to the shared Monday runner (dry_run) so the Saturday Discord
        # preview is the EXACT same plan as the dashboard's Run Screener / This
        # Week and Monday's live run — same CSP sizing and the same wheel-check
        # decisions (CC / defer / sell). A user checking Discord sees what they'd
        # see on the dashboard, even when away from their system.
        from monday_runner import run_monday

        settings         = _load_settings()
        compound_enabled = settings.get("compound_enabled", True)
        fund_budget      = settings.get("fund_budget", TOTAL_FUND_BUDGET)

        # Pre-fetch the account summary so the dry preview reuses a single
        # read-only connection for budgeting (mirrors the dashboard path and
        # avoids a second IBKR connect inside the CSP pipeline).
        account_summary = _fetch_account_summary(fund_budget) if compound_enabled else None

        outcome   = run_monday(dry_run=True, account_summary=account_summary)
        wheel     = outcome.get("wheel", {})
        csp       = outcome.get("csp", {})
        positions = csp.get("positions", [])

        exec_time = settings.get("execution_time", "10:00")
        log.info(f"\n📋 {len(positions)} CSP(s) queued for Monday {exec_time} PST  "
                 f"(budget=${csp.get('effective_budget', 0):,.0f}"
                 f"{'  compounding ON' if compound_enabled else ''})")

        from discord_poster import is_enabled, post_weekly_plan
        if is_enabled():
            post_weekly_plan(
                positions,
                wheel_plan=wheel.get("wheel_activity", []),
                freed_capital=wheel.get("freed_capital", 0.0),
                cc_premium=wheel.get("cc_premium", 0.0),
            )
            log.info("✅ Weekly plan posted to Discord")
    except Exception as e:
        log.error(f"❌ Preview error: {e}", exc_info=True)
    finally:
        loop.close()


# ── Saturday 8AM — assignment detection ───────────────────────
# Runs Saturday morning (not Friday afternoon) so IBKR has posted the
# prior day's option assignments/expirations overnight. Detecting on
# Friday 4:15PM misreported assigned puts as "expired worthless".

def run_assignment_detection():
    loop = _new_loop()
    now  = datetime.now(PST)
    if is_market_holiday(now.date()):
        log.info(f"⏭️  SATURDAY ASSIGNMENT DETECTION skipped — market holiday ({now.strftime('%Y-%m-%d')})")
        loop.close()
        return
    log.info("\n" + "=" * 65)
    log.info(f"🔍 SATURDAY ASSIGNMENT DETECTION — {now.strftime('%A %Y-%m-%d %H:%M %Z')}")
    log.info("=" * 65)
    try:
        from wheel_manager import detect_assignments
        state_before  = _load_state()
        known_tickers = {h["ticker"] for h in state_before.get("wheel_holdings", [])}

        called_away = detect_assignments()["called_away"]

        from discord_poster import is_enabled, post_weekly_review
        if is_enabled():
            state_after  = _load_state()
            today        = now.date().isoformat()
            new_ones     = [h for h in state_after.get("wheel_holdings", [])
                            if h["ticker"] not in known_tickers
                            and h.get("assignment_date") == today]
            settings      = _load_settings()
            fund_budget   = settings.get("fund_budget", TOTAL_FUND_BUDGET)
            goal_pct      = settings.get("goal_pct", 0.24)
            try:
                _, net_liq = _fetch_account_summary(fund_budget)
            except Exception:
                net_liq = None
            post_weekly_review(state_after, called_away or [], new_ones,
                                fund_budget=fund_budget, capital=fund_budget,
                                goal_pct=goal_pct, net_liq=net_liq)
    except Exception as e:
        log.error(f"❌ Assignment detection error: {e}", exc_info=True)
        _discord_alert(f"🚨 **YRVI** Saturday assignment detection failed: `{type(e).__name__}: {e}`")
    finally:
        loop.close()


# ── Monday 9:50AM — Discord pre-execution preview ─────────────

def run_discord_preview():
    now = datetime.now(PST)
    if not is_first_trading_day_of_week(now.date()):
        log.info(f"⏭️  Discord preview skipped — not the first trading day of the week ({now.strftime('%A %Y-%m-%d')})")
        return
    from discord_poster import is_enabled, post_preview
    if not is_enabled():
        return
    loop = _new_loop()
    log.info("📋 Discord preview — sizing positions...")
    try:
        from screener import get_top_targets
        from position_sizer import size_all
        state        = _load_state()
        context      = state.get("monday_context", {})
        skip_tickers = set(context.get("skip_tickers", []))
        freed        = context.get("freed_capital", 0.0)
        # wheel_check hasn't run yet — estimate from current holdings
        holdings     = state.get("wheel_holdings", [])
        reserved     = round(sum(
            h.get("shares", 0) * h.get("assigned_strike", 0.0)
            for h in holdings if h.get("shares", 0) > 0
        ), 2)
        active_count = sum(1 for h in holdings if h.get("shares", 0) > 0)
        targets      = get_top_targets(10)
        filtered     = [t for t in targets if t["ticker"] not in skip_tickers]
        budget       = TOTAL_FUND_BUDGET + freed - reserved
        # positions_per_50k: one slot per $50k (min 2), like the Monday run
        slots_total  = NUM_POSITIONS
        if get_settings().get("positions_per_50k", False):
            import trend
            slots_total = trend.slots(budget + reserved)
        target_n     = max(1, slots_total - active_count)
        positions    = size_all(filtered, budget=budget, num_positions=target_n)
        post_preview(positions, budget)
        log.info("✅ Discord preview posted")
    except Exception as e:
        log.error(f"❌ Discord preview error: {e}", exc_info=True)
    finally:
        loop.close()


# ── Monday — wheel check → CSP pipeline (one chained job) ─────

def run_pipeline():
    """The scheduled Monday job. Owns the SCHEDULING — is today the right day, is
    the gateway up, the dashboard's live status feed, the event loop, and what to
    say on Discord if the whole thing throws. The trading sequence itself belongs
    to monday_runner.run_monday, which this calls.

    It used to reimplement that sequence instead, and the two drifted: the
    reconcile was added to run_monday in v5.2.78 and never reached here, so for
    six versions the one run that trades unattended every week was the one run
    still trading on whatever state.json said — invisibly, because the alert that
    would have reported it only existed on the path that had the reconcile.
    Merged in v5.2.115 so there is one sequence and one place to change it.

    (The wheel check and CSP pipeline are chained in memory rather than as two
    cron jobs 5 min apart: a CC-selling wheel check runs the order-escalation
    ladder and can take 6+ min, overrunning the pipeline's start, which then read
    a stale monday_context — cc_premium 0, active_wheel_count 0, reserved 0 —
    dropping CC premium from the weekly total and over-filling CSP slots against
    capital already tied up in stock. Fixed v3.9.18, and now inherited from
    run_monday rather than re-established here.)
    """
    loop = _new_loop()
    now  = datetime.now(PST)
    if not is_first_trading_day_of_week(now.date()):
        log.info(f"⏭️  MONDAY RUN skipped — not the first trading day of the week ({now.strftime('%A %Y-%m-%d')})")
        loop.close()
        return
    log.info("\n" + "=" * 65)
    log.info(f"🗓️  MONDAY RUN — {now.strftime('%A %Y-%m-%d %H:%M %Z')}")
    log.info("=" * 65)
    if not _ibkr_reachable():
        msg = "IB Gateway unreachable before Monday run — trades will not execute"
        log.error(f"❌ {msg}")
        _discord_alert(f"🚨 **YRVI** {msg}. Check gateway login via Help → View Gateway.")
    # ── Live progress feed ───────────────────────────────────────────
    # Written from the very first second so the dashboard can swap the
    # Next-Execution countdown for live "Working on X" status for the WHOLE
    # workflow — both the wheel-check (CC) phase AND the CSP phase. Earlier this
    # only covered the CSP phase, so the multi-minute CC-selling phase showed
    # nothing. /api/run-status serves this file. Best-effort — never breaks the run.
    import json as _json
    _progress_file  = RUN_PROGRESS_FILE
    _ticker_results = []
    _phase          = {"name": "reconcile"}   # run_monday renames it at each boundary

    def _sched_progress(ticker=None, stage=None, result=None):
        if result:
            _ticker_results.append(result)
        try:
            _json.dump({
                "executing":      True,
                "current_phase":  _phase["name"],
                "current_ticker": ticker,
                "current_stage":  stage,
                "ticker_results": list(_ticker_results),
            }, open(_progress_file, "w"))
        except Exception:
            pass

    def _clear_progress():
        try:
            _json.dump({"executing": False, "current_phase": None,
                        "current_ticker": None, "current_stage": None,
                        "ticker_results": _ticker_results}, open(_progress_file, "w"))
        except Exception:
            pass

    def _set_phase(name):
        """run_monday calls this at each phase boundary. Push an update as well as
        record it, so the dashboard shows the transition the moment it happens
        rather than at the next per-ticker callback."""
        _phase["name"] = name
        _sched_progress(ticker=None, stage=None)

    # Flip the feed to "executing" before any IBKR work so the dashboard hides
    # the countdown immediately, not only once the CSP phase starts.
    _sched_progress(ticker=None, stage="starting run")

    started = datetime.now(PST)
    try:
        for attempt in range(1, MONDAY_RETRY_ATTEMPTS + 1):
            try:
                # The whole trading sequence — reconcile, wheel check, CSP pipeline,
                # cash sweep — lives in run_monday. client_id is passed explicitly:
                # the wheel check must use the SCHEDULER's IBKR id (2), not the API's
                # preview id (4), so a Run Now clicked mid-job cannot collide with it.
                # The retry re-runs this WHOLE sequence, reconcile included — that is
                # what makes it safe to repeat, not a resume from where it died.
                from monday_runner import run_monday
                from config import IBKR_CLIENT_ID_WHEEL
                if attempt > 1:
                    log.info(f"\n🔁 Monday run — retry {attempt - 1} of "
                             f"{MONDAY_RETRY_ATTEMPTS - 1}, re-running from the reconcile")
                result  = run_monday(dry_run=False, progress_callback=_sched_progress,
                                     client_id=IBKR_CLIENT_ID_WHEEL,
                                     phase_callback=_set_phase)
                outcome = result.get("csp", {})

                # Execution is over — restore the countdown.
                _clear_progress()

                log.info(f"\n✅ Done — {outcome.get('fills', 0)}/{outcome.get('target_fills', 0)} CSP fills  |  "
                         f"CSP ${outcome.get('csp_premium', 0):,.0f}  "
                         f"Total realized ${outcome.get('total_realized', 0):,.0f}")
                if attempt > 1:
                    _discord_alert(
                        f"✅ **YRVI** Monday run recovered on retry — the first attempt "
                        f"died on a gateway connection failure and the re-run completed "
                        f"({outcome.get('fills', 0)}/{outcome.get('target_fills', 0)} CSP fills)."
                    )
                break

            except (ConnectionError, TimeoutError) as e:
                # The wedge signature: ib_insync surfaces a severed socket as
                # ConnectionError("Socket disconnect"), and a gateway whose port
                # accepts but whose JVM is hung as a TimeoutError at apiStart.
                log.error(f"❌ Monday run connection error "
                          f"(attempt {attempt}/{MONDAY_RETRY_ATTEMPTS}): {e}", exc_info=True)

                if attempt >= MONDAY_RETRY_ATTEMPTS:
                    _discord_alert(
                        f"🚨 **YRVI** Monday run failed on a gateway connection error and "
                        f"the retry did not recover it: `{type(e).__name__}: {e}`. "
                        f"Click **Run Now** once the gateway is green — it re-runs the "
                        f"whole sequence and will not double-trade."
                    )
                    _clear_progress()
                    break

                elapsed_min = (datetime.now(PST) - started).total_seconds() / 60
                if elapsed_min > MONDAY_RETRY_DEADLINE_MIN:
                    # Past the point where retrying is the right call. The execution
                    # time is configured for fill quality; an hour late is a different
                    # trade from the one that was intended, and that is a decision for
                    # a human, not for a recovery path.
                    log.error(f"⏱️  {elapsed_min:.0f} min since the run began — past the "
                              f"{MONDAY_RETRY_DEADLINE_MIN} min retry deadline; not retrying")
                    _discord_alert(
                        f"🚨 **YRVI** Monday run failed on a gateway connection error "
                        f"{elapsed_min:.0f} min in — past the {MONDAY_RETRY_DEADLINE_MIN} "
                        f"min retry deadline, so it was NOT retried automatically. "
                        f"Click **Run Now** if you still want this week deployed."
                    )
                    _clear_progress()
                    break

                _sched_progress(ticker=None, stage="gateway failure — waiting to retry")
                time.sleep(MONDAY_RETRY_SETTLE_SEC)
                ready, why = False, "not probed"
                for _ in range(MONDAY_RETRY_PROBE_TRIES):
                    ready, why = _gateway_ready_for_retry()
                    if ready:
                        break
                    log.info(f"  ⏳ Not ready to retry — {why}")
                    time.sleep(MONDAY_RETRY_PROBE_GAP)

                if not ready:
                    log.error(f"🚫 Not retrying the Monday run — {why}")
                    _discord_alert(
                        f"🚨 **YRVI** Monday run died on a gateway connection error and "
                        f"was NOT retried: {why}. Nothing further was traded this run — "
                        f"check the account, then click **Run Now**."
                    )
                    _clear_progress()
                    break

                log.info(f"  ✅ {why} — retrying")

            except Exception as e:
                log.error(f"❌ Monday run error: {e}", exc_info=True)
                _discord_alert(f"🚨 **YRVI** Monday run (wheel check / CSP pipeline) failed: `{type(e).__name__}: {e}`")
                # Don't leave the feed stuck on "executing" — restore the countdown.
                _clear_progress()
                break
    finally:
        loop.close()


# ── Tuesday–Friday 3AM — auto-update check ────────────────────

_GITHUB_VERSION_URL = (
    "https://raw.githubusercontent.com/controllinghand/"
    "you_rock_fund/main/VERSION"
)


def run_auto_update():
    settings = _load_settings()
    if not settings.get("auto_update_enabled"):
        return

    from pathlib import Path
    import requests as req

    now = datetime.now(PST)
    log.info("\n" + "=" * 65)
    log.info(f"🔄 AUTO-UPDATE CHECK — {now.strftime('%A %Y-%m-%d %H:%M %Z')}")
    log.info("=" * 65)
    try:
        version_file = Path(__file__).parent / "VERSION"
        current = version_file.read_text().strip() if version_file.exists() else "unknown"

        r = req.get(_GITHUB_VERSION_URL, params={"_": int(now.timestamp())},
                    headers={"Cache-Control": "no-cache"}, timeout=10)
        r.raise_for_status()
        latest = r.text.strip()

        def _parse(v): return [int(x) for x in v.lstrip("v").split(".")]
        if _parse(current) >= _parse(latest):
            log.info(f"✅ Already up to date ({current})")
            return

        log.info(f"⬆️  Update available: {current} → {latest} — delegating to API")

        # The api container has the /host_repo bind-mount and upgrade logic.
        # Calling it keeps all git/build logic in one place.
        res = req.post("http://api:8000/api/version/upgrade", timeout=90)
        data = res.json()
        if data.get("success"):
            log.info("🚀 Upgrade launched — containers will restart momentarily")
            _discord_alert(f"⬆️ **YRVI** Auto-updating {current} → {latest} — rebuilding now…")
        else:
            log.error(f"❌ Upgrade failed: {data.get('output', '')[:300]}")
            _discord_alert(f"❌ **YRVI** Auto-update failed: `{data.get('output', '')[:200]}`")

    except Exception as e:
        log.error(f"❌ Auto-update error: {e}", exc_info=True)
        _discord_alert(f"❌ **YRVI** Auto-update check failed: `{type(e).__name__}: {e}`")


# ── Tuesday–Thursday 9AM — daily risk monitor ─────────────────

def run_risk_monitor():
    loop = _new_loop()
    now  = datetime.now(PST)
    if is_market_holiday(now.date()):
        log.info(f"⏭️  DAILY RISK MONITOR skipped — market holiday ({now.strftime('%Y-%m-%d')})")
        loop.close()
        return
    log.info("\n" + "=" * 65)
    log.info(f"📊 DAILY RISK MONITOR — {now.strftime('%A %Y-%m-%d %H:%M %Z')}")
    log.info("=" * 65)
    try:
        from risk_manager import run_daily_monitor
        run_daily_monitor()
    except Exception as e:
        log.error(f"❌ Risk monitor error: {e}", exc_info=True)
    finally:
        loop.close()


# ── Thu/Fri 12:30PM — cash-sweep end-of-week sell ─────────────
# Scheduled on BOTH Thursday and Friday; the job only actually sells on whichever
# is the week's last trading day (Friday normally, Thursday when Friday is a market
# holiday such as Good Friday). sell_park() itself no-ops when there's nothing
# parked, so a Thursday firing in a normal week is a cheap check.

def _cash_park_stranded(now) -> bool:
    """True if an open cash_park position was bought BEFORE this week's Monday — i.e.
    its end-of-week sell must have failed (e.g. a gateway wedge), leaving cash parked
    into a new week. Such a position should be sold on the next trading day, not left
    stranded until the following Friday."""
    try:
        from datetime import timedelta
        cp = _load_state().get("cash_park")
        if not cp or cp.get("status") != "open" or not cp.get("shares"):
            return False
        bd = cp.get("buy_date")
        if not bd:
            return False
        buy_d = datetime.fromisoformat(str(bd)).date()
        week_monday = now.date() - timedelta(days=now.date().weekday())
        return buy_d < week_monday
    except Exception:
        return False


def run_cash_park_sell():
    loop = _new_loop()
    now  = datetime.now(PST)
    # YRVI-MT 🚢 holds its QQQ across weeks while the trend gate is on; the Monday
    # run sells it when the gate turns off. No end-of-week round trip.
    import trend
    if trend.active(_load_settings()):
        log.info("⏭️  CASH SWEEP SELL skipped — trend filter (YRVI-MT) holds QQQ across weeks")
        loop.close()
        return
    # Normally sell only on the week's last trading day. But also sell a STRANDED
    # position — one bought in a prior week whose end-of-week sell failed — so a
    # one-off gateway wedge doesn't leave cash parked for a whole extra week. The job
    # fires Mon–Fri; on non-last days it's a cheap no-op unless a position is stranded.
    is_last  = is_last_trading_day_of_week(now.date())
    stranded = _cash_park_stranded(now)
    if not (is_last or stranded):
        log.info(f"⏭️  CASH SWEEP SELL skipped — {now.strftime('%A %Y-%m-%d')} is not the "
                 f"last trading day and no stranded position")
        loop.close()
        return
    log.info("\n" + "=" * 65)
    log.info(f"💵 CASH SWEEP SELL — {now.strftime('%A %Y-%m-%d %H:%M %Z')}"
             + ("  (recovering stranded position)" if stranded and not is_last else ""))
    log.info("=" * 65)
    try:
        from cash_park import sell_park
        sell_park(dry_run=False)
    except Exception as e:
        log.error(f"❌ Cash sweep sell error: {e}", exc_info=True)
        _discord_alert(f"🚨 **YRVI** Cash sweep sell job failed: `{type(e).__name__}: {e}`")
    finally:
        loop.close()


# ── Scheduler main ─────────────────────────────────────────────

def main():
    settings = _load_settings()
    exec_h, exec_m = _parse_exec_time(settings)
    prev_h, prev_m = _offset_time(exec_h, exec_m, 10)   # Discord preview: exec − 10 min
    wheel_h, wheel_m = _offset_time(exec_h, exec_m, 5)  # Wheel check:     exec − 5 min

    def fmt(h, m):
        ampm = "AM" if h < 12 else "PM"
        h12  = h % 12 or 12
        return f"{h12}:{m:02d} {ampm} PST"

    # job_defaults: survive brief host suspends (e.g. laptop maintenance sleep).
    # If the host freezes across a job's fire time, run it on wake as long as we
    # woke within 30 min — bounded so an overnight/weekend sleep can't fire a
    # trade hours late. coalesce collapses a backlog into a single run.
    scheduler = BlockingScheduler(
        timezone=PST,
        job_defaults={"misfire_grace_time": 1800, "coalesce": True},
    )

    scheduler.add_job(
        run_screener_preview,
        trigger="cron", day_of_week="sat", hour=18, minute=0,
        id="saturday_preview", name="Saturday Screener Preview"
    )
    scheduler.add_job(
        run_assignment_detection,
        trigger="cron", day_of_week="sat", hour=8, minute=0,
        id="saturday_assignment", name="Saturday Assignment Detection"
    )
    scheduler.add_job(
        run_discord_preview,
        trigger="cron", day_of_week="mon,tue", hour=prev_h, minute=prev_m,
        id="monday_discord_preview", name="Weekly Discord Preview"
    )
    # Wheel check → CSP pipeline run as ONE chained job (no state.json hand-off
    # race). It fires at the wheel-check time so CCs are still priced near the
    # open; the CSP pipeline then runs immediately after the wheel check returns.
    scheduler.add_job(
        run_pipeline,
        trigger="cron", day_of_week="mon,tue", hour=wheel_h, minute=wheel_m,
        id="monday_execution", name="Weekly Wheel Check + CSP Execution"
    )
    scheduler.add_job(
        run_risk_monitor,
        trigger="cron", day_of_week="tue,wed,thu", hour=9, minute=0,
        id="daily_risk_monitor", name="Daily Risk Monitor"
    )
    # Cash-sweep sell — fires Mon–Fri at 12:30 PM PST. run_cash_park_sell acts on the
    # week's last trading day (Friday, or Thursday when Friday is a holiday) AND on any
    # earlier day if a position is stranded from a prior week (its end-of-week sell
    # failed, e.g. a gateway wedge) — so a one-off failure is recovered the next
    # trading day instead of leaving cash parked a whole extra week. No-op otherwise.
    scheduler.add_job(
        run_cash_park_sell,
        trigger="cron", day_of_week="mon,tue,wed,thu,fri", hour=12, minute=30,
        id="cash_park_sell", name="Cash Sweep End-of-Week / Stranded Sell"
    )
    scheduler.add_job(
        run_auto_update,
        trigger="cron", day_of_week="wed,thu,fri", hour=3, minute=0,
        id="auto_update", name="Auto-Update Check"
    )
    scheduler.add_job(
        _write_heartbeat,
        trigger="interval", seconds=60,
        id="heartbeat", name="Scheduler Heartbeat"
    )
    # Dead-man's switch: page Discord if the api watchdog stops checking in.
    scheduler.add_job(
        check_api_watchdog_heartbeat,
        trigger="interval", seconds=300,
        id="watchdog_deadman", name="API Watchdog Dead-Man Check"
    )

    _write_heartbeat()
    _clear_stale_run_progress()
    log.info("\n" + "=" * 65)
    log.info("🗓️  YOU ROCK FUND SCHEDULER — Running")
    log.info(f"   Current time : {datetime.now(PST).strftime('%A %Y-%m-%d %H:%M %Z')}")
    log.info("   • Friday     4:15 PM PST  — assignment detection (skipped on Good Friday)")
    log.info("   • Saturday   6:00 PM PST  — screener preview")
    log.info(f"   • Mon/Tue*  {fmt(prev_h, prev_m):>11}  — Discord preview (if webhook set)")
    log.info(f"   • Mon/Tue*  {fmt(wheel_h, wheel_m):>11}  — wheel check (stop loss + CCs) → CSP execution  ← configured {fmt(exec_h, exec_m)}")
    log.info("   • Tue–Thu    9:00 AM PST  — daily risk monitor (skipped on holidays)")
    log.info("   • Thu/Fri   12:30 PM PST  — cash-sweep sell (last trading day only; if enabled)")
    log.info("   • Wed–Fri    3:00 AM PST  — auto-update check (if enabled in settings)")
    log.info("   * Shifts to Tuesday when Monday is a market holiday")
    log.info("   Press Ctrl+C to stop")
    log.info("=" * 65 + "\n")

    try:
        scheduler.start()
    except KeyboardInterrupt:
        log.info("\n⛔ Scheduler stopped")
        scheduler.shutdown()


if __name__ == "__main__":
    main()
