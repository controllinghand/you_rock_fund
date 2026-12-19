"""
Monday runner — the single source of truth for "what happens on Monday".

The exact same code path is used by:
  • scheduler.py        — Mon wheel check (exec−5) + CSP pipeline (configured exec time) (live)
  • Run Now    (api)    — execute the full Monday sequence on demand (live)
  • Run Screener (api)  — preview the full Monday sequence (dry_run, no side effects)

run_monday(dry_run) ties the two halves together:

    run_wheel_check(dry_run)                       # keep / sell / write-CC decisions
        │  → freed_capital, skip_tickers, cc_premium, shares_sold_pnl, ...
        ▼
    run_csp_pipeline(context, dry_run)             # size + (optionally) execute CSPs

When dry_run is True nothing is placed, persisted, or posted — the call returns the
plan so the dashboard can show exactly what Monday will do.
"""
import json
import logging
import math
from datetime import datetime, date, timedelta

from config import (
    IBKR_HOST, IBKR_PORT, IBKR_CLIENT_ID, IBKR_CLIENT_ID_PREVIEW, ACCOUNT,
    NUM_POSITIONS, TOTAL_FUND_BUDGET, get_settings,
)

log = logging.getLogger(__name__)
# Operator-local time (Dashboard → Settings → Timezone). Aliased to the
# historical name so existing datetime.now(PST) call sites read unchanged.
from app_timezone import LOCAL_TZ as PST  # noqa: E402
STATE_FILE = "state.json"
TRADE_LOG_FILE = "trade_log.json"


# ── Helpers ────────────────────────────────────────────────────

def _load_state() -> dict:
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _week_premium_from_trade_log(week_monday: str):
    """(csp_premium, cc_premium) gross, summed from trade_log.json for the week
    (Mon..Sun of `week_monday`), split by right (P→CSP, C→CC). Durable source of
    truth so a pipeline RE-RUN can't overwrite the week's real premium with 0 —
    the accumulator-only path zeroed it on any recovery/Run-Now re-run (#71).
    Returns (None, None) if the log can't be read/parsed."""
    try:
        with open(TRADE_LOG_FILE) as f:
            entries = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None, None
    try:
        wk_start = date.fromisoformat(week_monday)
    except (TypeError, ValueError):
        return None, None
    wk_end = wk_start + timedelta(days=6)
    csp = cc = 0.0
    for e in entries:
        try:
            ed = date.fromisoformat(str(e.get("entry_date", ""))[:10])
        except (TypeError, ValueError):
            continue
        if e.get("dry_run"):
            continue        # never real premium (the writer skips these too)
        if wk_start <= ed <= wk_end:
            prem = e.get("total_premium") or 0.0
            if e.get("right") == "P":
                csp += prem
            elif e.get("right") == "C":
                cc += prem
    return round(csp, 2), round(cc, 2)


def _write_weekly_pnl(csp_premium: float, context: dict, fund_budget: float = 0,
                      net_liq: float = None, manual: bool = False) -> float:
    """Assemble weekly_pnl from CSP premium + wheel-check context, persist it, and
    post Discord results. Returns total_realized. Shared by the normal and the
    'no remaining CSP slots' code paths so P&L is consistent either way."""
    cc_premium      = context.get("cc_premium", 0.0)
    shares_sold_pnl = context.get("shares_sold_pnl", 0.0)

    now   = datetime.now(PST)
    # Key the week by its Monday — same convention as reconciler._week_monday —
    # so an off-Monday run (holiday, misfire recovery, manual Run Now) overwrites
    # rather than spawning a second ytd_tracker row the Flex merge then preserves.
    week_monday = (now - timedelta(days=now.weekday())).strftime("%Y-%m-%d")

    # Prefer the durable trade_log for premium so a RE-RUN (Run Now / recovery /
    # off-Monday) — where nothing new is collected — can't zero the week (#71).
    tl_csp, tl_cc = _week_premium_from_trade_log(week_monday)
    if tl_csp is not None:
        csp_premium, cc_premium = tl_csp, tl_cc

    state = _load_state()
    prev  = state.get("weekly_pnl", {})
    # Likewise don't let a re-run with no new share sales zero a realized stock
    # P&L already recorded for this same week.
    if not shares_sold_pnl and prev.get("week_start") == week_monday:
        shares_sold_pnl = prev.get("shares_sold_pnl", 0.0)

    # Carry forward the cash-sweep realized P&L: it's booked later in the week by
    # cash_park.sell_park(), so a Monday re-run for the SAME week must not drop it.
    # A new week starts fresh at 0 (the ETF for that week hasn't been sold yet).
    park_pnl = prev.get("park_pnl", 0.0) if prev.get("week_start") == week_monday else 0.0
    # Plus a sale this run made before this week's row existed (a park left open
    # from an earlier week, sold at the start of the run) — queued by
    # cash_park._record_park_pnl and drained here, like pending_called_away below.
    pending_park = state.pop("pending_park_pnl", 0.0) or 0.0
    if pending_park:
        log.info(f"  🅿️  Booking cash-sweep P&L ${pending_park:+,.2f} from a park sold this run")
        park_pnl += pending_park

    # Realized stock P&L from shares CALLED AWAY, queued by detect_assignments —
    # Saturday's or this morning's. Draining the queue here (and clearing it in the
    # same write) is what books it exactly once: detection runs up to twice a week
    # and can re-run, but this assembly is the only place weekly_pnl is written.
    # Booked into the week being assembled rather than the week the call-away
    # happened, because that week's P&L is already closed and posted.
    pending           = state.pop("pending_called_away", []) or []
    called_away_pnl   = round(sum(e.get("stock_pnl", 0.0) for e in pending), 2)
    if pending:
        log.info(f"  📤 Booking called-away stock P&L ${called_away_pnl:+,.0f} from "
                 f"{len(pending)} holding(s): "
                 + ", ".join(f"{e['ticker']} ${e.get('stock_pnl', 0.0):+,.0f}"
                             for e in pending))
    # A same-week re-run drains an empty queue — carry the booked figure forward so
    # it isn't zeroed, exactly as shares_sold_pnl and park_pnl are.
    if not pending and prev.get("week_start") == week_monday:
        called_away_pnl = prev.get("called_away_pnl", 0.0)

    total_realized  = round(csp_premium + cc_premium + shares_sold_pnl
                            + called_away_pnl + park_pnl, 2)
    state["weekly_pnl"] = {
        "week_start":      week_monday,
        "csp_premium":     round(csp_premium, 2),
        "cc_premium":      round(cc_premium, 2),
        "shares_sold_pnl": round(shares_sold_pnl, 2),
        "called_away_pnl": called_away_pnl,
        "park_pnl":        round(park_pnl, 2),
        "total_realized":  total_realized,
        "last_updated":    datetime.now().isoformat(),
    }
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)

    try:
        from discord_poster import is_enabled, post_weekly_results
        if is_enabled():
            settings = get_settings()
            capital  = settings.get("fund_budget", TOTAL_FUND_BUDGET)
            goal_pct = settings.get("goal_pct", 0.24)
            nl       = net_liq
            deployed = None
            # Always take the deployed snapshot, even when net_liq was passed in:
            # it must reflect the broker AFTER this run's fills, which is exactly
            # the number that would have caught the 2026-08-17 margin breach.
            try:
                _, fetched_nl, deployed = _fetch_account_and_deployed(capital)
                if nl is None:
                    nl = fetched_nl
            except Exception:
                pass
            post_weekly_results(_load_state(), fund_budget=fund_budget,
                                capital=capital, goal_pct=goal_pct, net_liq=nl,
                                manual=manual, deployed=deployed)
    except Exception as e:
        log.warning(f"  ⚠️  Discord weekly results post failed: {e}")

    return total_realized


def _discord_alert(message: str) -> None:
    """Plain-text Discord alert (mirrors cash_park._discord_alert). No-op when
    Discord is disabled or unconfigured; never raises."""
    try:
        if not get_settings().get("discord_webhook_enabled", True):
            return
        from secrets_client import get_secret
        webhook = get_secret("discord_webhook_url", "DISCORD_WEBHOOK_URL")
        if not webhook:
            return
        import requests
        requests.post(webhook, json={"content": message}, timeout=5)
    except Exception as e:
        log.warning(f"  ⚠️  Discord alert failed: {e}")


def _reconcile_before_run(dry_run: bool = False) -> dict:
    """Re-sync wheel_holdings against live IBKR positions before Monday acts.

    state.json is a CACHE; IBKR is the source of truth for what we hold. Keeping
    them in sync is detect_assignments()'s job on Saturday — but that is a
    scheduled job, and a scheduled job that fails leaves Monday trading on a
    stale picture with nothing to notice. On the live box the weekend run fails
    routinely (gateway 2FA), so this is the normal case, not the edge case.

    What stale state actually costs: a holding whose shares went to 0 in state
    and was later re-assigned is skipped entirely by the per-holding loop
    ("N shares — skipping"), so no covered call is written and the stop loss is
    never evaluated on it. Silent inaction on real stock, with no alert.

    Reconciling here rather than reimplementing it inside run_wheel_check's
    Step 0 is deliberate: Step 0 only ADOPTS unknown tickers, and writing a
    second reconciler against tranches/assigned_strike is how the P&L basis —
    the one number that cannot be rebuilt from the broker — gets corrupted.

    Runs unconditionally rather than on a staleness heuristic: it is idempotent
    (a clean box logs "existing — unchanged"), costs ~3s, and a heuristic is one
    more thing to get wrong.

    It PERSISTS on a preview too (v5.2.114). "Dry run" means places no orders and
    changes no decision — and correcting the cache to match the broker is neither.
    It is bookkeeping the broker already did. Leaving Run Screener unable to heal
    meant a box could show the operator exactly what was wrong, repeatedly, and
    still need a live run to fix it. NOTE for anyone testing with a hand-seeded
    holding in state.json: Run Screener will now clear it, because IBKR does not
    have it. Seed a name the account really holds, or expect it to be reconciled
    away.

    Drift is ALERTED, not just fixed. Healing quietly would hide that the
    weekend job is failing — the same way a broken soft restart stayed invisible
    for a month because the fallback always recovered things.

    The bail is deliberately narrow (v5.2.113). It used to fire whenever IBKR
    reported no STOCK, which is also what a correct read of a CSP-only week looks
    like — and because it returned before the rebuild, the stale rows that
    triggered it survived to trigger it again. It now fires only when the broker
    returned nothing at all and that emptiness could not be confirmed against
    GrossPositionValue.

    Never fatal: on error it logs and lets the run proceed, which is exactly the
    behaviour that exists today. A reconcile that could abort Monday would be a
    worse failure than the drift it prevents.
    """
    try:
        from wheel_manager import detect_assignments
        log.info("🔄 Reconciling wheel holdings against live IBKR positions…")
        # persist=True even on a preview — see the docstring.
        result = detect_assignments(dry_run=dry_run, persist=True)
        # Alerts fire on whichever pass actually wrote the correction, preview or
        # not: it is the write that needs a witness. Tagged so the reader can tell
        # a preview-driven heal from a Monday one.
        tag = " (Run Screener)" if dry_run else ""

        if result.get("bailed"):
            msg = (f"⚠️ **YRVI** Monday reconcile{tag} INCONCLUSIVE — IBKR returned no "
                   f"open positions at all and that could not be confirmed as a flat "
                   f"account, so {len(result.get('unexplained', []))} holding(s) with "
                   f"shares were left alone: {', '.join(result.get('unexplained', []))}. "
                   f"State untouched; the run continues on the existing picture. "
                   f"Verify positions.")
            log.error(f"  ❌ {msg}")
            _discord_alert(msg)
            return result

        drift  = (result.get("share_corrections") or []) + (result.get("new_assignments") or [])
        purged = result.get("purged") or []
        if purged:
            log.info(f"  🧹 Cleared {len(purged)} stale 0-share holding(s): "
                     f"{', '.join(purged)}")
        # A called-away holding also appears in `dropped` (same predicate: had
        # shares, gone from the broker), so report it FIRST and suppress the plain
        # line for it. Otherwise the alert says "BE no longer held" about shares
        # that were called away at a known strike for a known P&L — the vaguest
        # available description of the most interesting thing in the message.
        # That is what David's box reported on 2026-09-11: correct bookkeeping,
        # and an alert that mentioned neither the strike nor the −$500.
        called_away = result.get("called_away") or []
        ca_tickers  = {h.get("ticker") for h in called_away}

        if drift or result.get("dropped") or called_away:
            bits = []
            for c in result.get("share_corrections", []):
                bits.append(f"{c['ticker']} {c['was']}→{c['now']} shares")
            for h in result.get("new_assignments", []):
                bits.append(f"{h['ticker']} +{h['shares']} (new assignment)")
            for h in called_away:
                strike = h.get("current_cc_strike") or h.get("assigned_strike") or 0.0
                bits.append(
                    f"{h.get('ticker')} {h.get('shares', 0)} shares called away "
                    f"@ ${strike:,.2f} — stock P&L ${h.get('_stock_pnl', 0.0):+,.0f}")
            for t in result.get("dropped", []):
                if t in ca_tickers:
                    continue
                bits.append(f"{t} no longer held")
            for t in purged:
                bits.append(f"{t} stale 0-share row cleared")
            detail = "; ".join(bits)
            log.warning(f"  ⚠️  State was STALE — reconciled from IBKR: {detail}")
            # Conditional, not asserted. The old wording told the reader flatly
            # that the weekend detection had failed — but a call-away spotted by a
            # FRIDAY preview happened hours ago, and Saturday's job has not had its
            # turn yet. Accusing a job that was never due is how an alert teaches
            # people to stop reading it.
            _discord_alert(
                f"⚠️ **YRVI** Monday reconcile{tag} corrected a stale state.json: "
                f"{detail}.\nIf the Saturday assignment detection had already run "
                f"since this happened, it did not complete — worth checking why, "
                f"since this only caught it by re-checking."
            )
        else:
            log.info("  ✅ Holdings already match IBKR — no drift")
        return result
    except Exception as e:
        # Deliberately non-fatal: see docstring.
        log.error(f"  ❌ Reconcile failed (non-fatal, continuing on existing state): {e}",
                  exc_info=True)
        return {"error": str(e)}


def _fetch_account_and_deployed(fallback: float) -> tuple[float, float, dict | None]:
    """Account summary + committed-capital snapshot in ONE read-only connection.

    Returns (effective_budget, net_liq, deployed). `deployed` is the capital.py
    dict built from LIVE IBKR positions — never state.json, which on 2026-08-17
    was missing a filled CSP and would have reported the account comfortably
    inside its cash while it was ~$25k onto margin. None if positions couldn't
    be read; the budget half still works, since it is the older contract.
    """
    deployed = None
    try:
        from ib_insync import IB
        ib = IB()
        ib.connect(IBKR_HOST, IBKR_PORT, clientId=IBKR_CLIENT_ID, readonly=True)
        summary = ib.accountSummary(ACCOUNT)
        by_tag  = {v.tag: float(v.value) for v in summary
                   if v.tag in ("BuyingPower", "NetLiquidation", "TotalCashValue")}
        try:
            from capital import compute_deployed, from_ib_positions
            ib.reqPositions()
            ib.sleep(2)
            # Parked cash-sweep shares are deployed, but they are not wheel stock
            # backing a covered call — give them their own bucket.
            _park = (_load_state().get("cash_park") or {})
            deployed = compute_deployed(
                from_ib_positions(ib.positions(ACCOUNT)),
                cash=by_tag.get("TotalCashValue"),
                net_liq=by_tag.get("NetLiquidation"),
                park_symbol=_park.get("instrument") if _park.get("status") == "open" else None,
            )
            log.info(f"  📊 Deployed ${deployed['total_deployed']:,.0f} "
                     f"(CSP ${deployed['csp_collateral']:,.0f} + stock "
                     f"${deployed['stock_value']:,.0f})"
                     + (f"  ⚠️ ON MARGIN by ${deployed['cash_shortfall']:,.0f}"
                        if deployed.get("on_margin") else ""))
        except Exception as de:
            log.warning(f"  ⚠️  Could not compute deployed capital: {de}")
        ib.disconnect()
        bp      = by_tag.get("BuyingPower")
        net_liq = by_tag.get("NetLiquidation")
        if bp and bp > 0 and net_liq and net_liq > 0:
            effective = min(bp, net_liq)
            log.info(f"  💹 Compound mode: net_liq=${net_liq:,.0f}  "
                     f"buying_power=${bp:,.0f}  using=${effective:,.0f}")
            return effective, net_liq, deployed
        log.warning("  ⚠️  Account summary incomplete — using fund budget fallback")
    except Exception as e:
        log.warning(f"  ⚠️  Could not fetch account summary ({e}) — using fund budget fallback")
    return fallback, fallback, deployed


def _fetch_account_summary(fallback: float) -> tuple[float, float]:
    """(effective_budget, net_liq), read-only. Kept at its original two-value
    signature — several callers here and the mirror in scheduler.py depend on it.
    Delegates to _fetch_account_and_deployed."""
    effective, net_liq, _ = _fetch_account_and_deployed(fallback)
    return effective, net_liq


def _compute_effective_budget(compound_enabled: bool, cash_account: bool,
                              account_summary: tuple, fund_budget: float,
                              freed_capital: float, reserved_capital: float) -> tuple:
    """CSP deployment budget + (buying_power, net_liq). Extracted so it's computed
    even when there are no CSP slots to fill (target_fills=0) — the cash sweep derives
    its remainder = effective_budget − total_capital, and zeroing the budget on an
    all-wheel week made an account with real idle cash look empty."""
    net_liq = None
    buying_power = None
    if compound_enabled:
        if account_summary is not None:
            buying_power, net_liq = account_summary
        else:
            buying_power, net_liq = _fetch_account_summary(fund_budget)
        if cash_account:
            # Cash (non-margin) account: BuyingPower IS real settled cash (excludes
            # wheel stock); + freed adds the sale proceeds. reserved not subtracted
            # (cost basis goes falsely negative when underwater).
            effective_budget = max(0.0, buying_power) + freed_capital
            log.info(f"  📊 Budget: buying_power=${buying_power:,.0f}  net_liq=${net_liq:,.0f}  "
                     f"freed=${freed_capital:,.0f}  effective=${effective_budget:,.0f}  "
                     f"(cash account — reserved not subtracted)")
        else:
            # Margin/paper: deployable = net_liq − capital in KEPT holdings. Do NOT add
            # freed — the sold stock is already inside net_liq (adding proceeds
            # double-counts; was producing budgets above net_liq).
            effective_budget = max(0.0, min(buying_power, net_liq - reserved_capital))
            log.info(f"  📊 Budget: buying_power=${buying_power:,.0f}  net_liq=${net_liq:,.0f}  "
                     f"reserved=${reserved_capital:,.0f}  freed=${freed_capital:,.0f} (already in net_liq, not added)  "
                     f"effective=${effective_budget:,.0f}  (compounding ON)")
        if net_liq and net_liq > 0 and effective_budget > net_liq:
            log.info(f"  🧢 Budget capped at net_liq=${net_liq:,.0f} (was ${effective_budget:,.0f})")
            effective_budget = net_liq
    else:
        effective_budget = fund_budget + freed_capital - reserved_capital
        log.info(f"  📊 Budget: base=${fund_budget:,.0f}  freed=${freed_capital:,.0f}  "
                 f"reserved=${reserved_capital:,.0f}  effective=${effective_budget:,.0f}  (compounding OFF)")
    return effective_budget, buying_power, net_liq


# ── CSP pipeline (Monday 10:00 half) ───────────────────────────

def _topup_spare_fn(effective_budget: float, context: dict):
    """The top-up's spare-cash reader: cash_park.spare_cash — the exact figure the
    sweep would park — with this week's premium always included (spending premium
    is the point of the top-up), and its no-margin caps intact: settled cash less
    every open put's collateral, and on a margin account 2% of net liq held back."""
    from cash_park import spare_cash

    def _fn(ib, csp_premium: float) -> float:
        sc = spare_cash(ib, {"effective_budget": effective_budget, "csp_premium": csp_premium},
                        context, dry_run=False, include_prem=True)
        amount = max(0.0, min(sc["base"], sc["cash_cap"]))
        log.info(f"  ➕ Spare cash ${amount:,.2f} = min(base ${sc['base']:,.2f} "
                 f"[{sc['basis']} + premium], no-margin cap ${sc['cash_cap']:,.2f})  "
                 f"committed_csp=${sc['committed_csp']:,.2f}")
        return amount
    return _fn


def run_csp_pipeline(context: dict, dry_run: bool = False,
                     progress_callback=None, account_summary: tuple = None,
                     manual: bool = False) -> dict:
    """
    Screen → size → (execute) CSPs, applying the wheel check's results.

    context provides the outputs of run_wheel_check (or a persisted monday_context):
      skip_tickers, freed_capital, reserved_capital, active_wheel_count,
      cc_premium, shares_sold_pnl

    dry_run: size only, place no orders, write no state, post no Discord.
    account_summary: optional (buying_power, net_liq) to avoid an extra IBKR
      connection during a preview; when None and compounding, it is fetched live.

    Note: module (re)loading is the caller's responsibility — the API endpoints
    reload config/screener/etc. before calling so dashboard changes take effect;
    the long-running scheduler deliberately does not reload mid-process.
    """
    from screener import get_top_targets
    from position_sizer import size_all

    # Recovery dedup: tickers that already have an open short put (from the wheel
    # check's live IBKR snapshot). We skip re-selling them and count them toward
    # the fill target so a re-run only fills the *remaining* slots.
    already_open_puts  = list(context.get("open_short_put_tickers", []))
    skip_tickers       = set(context.get("skip_tickers", [])) | set(already_open_puts)
    # A cash-sweep sale at the start of the run frees cash exactly as a wheel share
    # sale does, so it joins the same pool (and gets the same margin-account rule:
    # not added there, because the parked stock was already inside net_liq).
    freed_capital      = (context.get("freed_capital", 0.0) or 0.0) \
                       + (context.get("park_proceeds", 0.0) or 0.0)
    reserved_capital   = context.get("reserved_capital", 0.0)
    active_wheel_count = context.get("active_wheel_count", 0)
    open_csp_count     = len(already_open_puts)

    mode = "DRY RUN" if dry_run else "LIVE"
    log.info(f"⏰ CSP PIPELINE [{mode}]")
    if context.get("skip_tickers"):
        log.info(f"  🚫 Skipping wheel-exit tickers: {set(context.get('skip_tickers', []))}")
    if already_open_puts:
        log.info(f"  ♻️  CSP already open (recovery): {already_open_puts}")
    if freed_capital:
        log.info(f"  💰 Freed capital added to pool: ${freed_capital:,.0f}")

    # Read sizing settings LIVE so the long-running scheduler matches the
    # module-reloading preview/Run-Now paths — Run Screener, Run Now and the
    # live 9:55 run all size against the same num_positions / fund_budget.
    settings         = get_settings()
    compound_enabled = settings.get("compound_enabled", True)
    cash_account     = settings.get("cash_account", False)
    num_positions    = settings.get("num_positions", NUM_POSITIONS)
    fund_budget      = settings.get("fund_budget", TOTAL_FUND_BUDGET)
    # Default DENY (#82): don't open a NEW CSP on a stock we already hold shares of
    # — that would create a second tranche at a different strike. Turn on to allow
    # adding to an existing position.
    allow_add        = settings.get("wheel_allow_add_to_position", False)
    if not allow_add:
        held = [t for t in context.get("held_tickers", []) if t not in skip_tickers]
        if held:
            log.info(f"  🚫 One-position-per-ticker (wheel_allow_add_to_position off) — "
                     f"not opening new CSPs on already-held: {held}")
        skip_tickers |= set(context.get("held_tickers", []))

    # Remaining CSP slots = total − wheel holdings − already-open CSPs
    target_fills = max(0, num_positions - active_wheel_count - open_csp_count)

    # Monthly puts (YRVI-CSP-M): new puts only open in the cycle's entry window,
    # the first Monday after the monthly expiry plus one catch-up Monday. On other
    # Mondays the open monthlies normally fill every slot already. If one didn't
    # fill, it stays empty until the next cycle rather than opening a put with only
    # 1–2 weeks left. A dry run (Run Screener / Saturday preview) still sizes the
    # plan so the next entry can be previewed.
    # A week where no new puts may open (monthly outside its window, trend filter's
    # gate shut). The per-$50k slot count below never reopens those slots.
    slots_gated = False

    import tenor
    monthly = tenor.cycle() if tenor.active(settings) == tenor.MONTHLY else None
    if monthly and not monthly["in_window"] and target_fills > 0:
        if dry_run:
            log.info(f"  🌙 Monthly puts — outside the entry window; previewing the "
                     f"{monthly['next_entry']} entry (expiry {monthly['next_expiry']})")
        else:
            log.info(f"  🌙 Monthly puts — {target_fills} open slot(s) wait for the next entry "
                     f"{monthly['next_entry']} (current cycle expires {monthly['next_expiry']})")
            target_fills = 0
            slots_gated  = True

    # YRVI-MT 🚢: new puts open only in a put-gate week (SPY at or below its 50-day
    # average on Friday's close). A QQQ-park or cash week opens none, like the
    # website fund; covered calls on wheel shares were already written regardless.
    trend_week = context.get("trend")
    if trend_week and not trend_week.get("csp_gate") and target_fills > 0:
        why = ("no Friday snapshot — covered calls only" if trend_week.get("calls_only")
               else "QQQ park week (uptrend)" if trend_week.get("park_gate") else "cash week")
        log.info(f"  🚢 Trend filter: put gate closed — {why}; no new puts "
                 f"({target_fills} slot(s) stay open)")
        target_fills = 0
        slots_gated  = True

    # Compute the budget up front — even on an all-wheel week — so the cash sweep can
    # always derive remainder = effective_budget − total_capital (zeroing it here made
    # an all-wheel account with real idle cash look empty).
    effective_budget, buying_power, net_liq = _compute_effective_budget(
        compound_enabled, cash_account, account_summary, fund_budget,
        freed_capital, reserved_capital)

    # Positions per $50k (positions_per_50k, opt-in, v5.2.170): the website funds'
    # rule — one slot per $50k of net liq, never fewer than 2 (trend.slots, the
    # same count YRVI-MT uses) — in place of the fixed num_positions, so a box can
    # match its website fund. Budget is still split evenly across the slots.
    if (settings.get("positions_per_50k", False) and not trend_week and not slots_gated):
        import trend
        num_positions = trend.slots(net_liq or fund_budget)
        target_fills  = max(0, num_positions - active_wheel_count - open_csp_count)
        log.info(f"  🧮 Positions per $50k: {num_positions} slot(s) at net liq "
                 f"${(net_liq or 0):,.0f} → {target_fills} open "
                 f"({active_wheel_count} wheel + {open_csp_count} open CSP)")

    # YRVI-MT slots replace num_positions: max(2, NAV/$50k) in all, less the wheel
    # holdings and open puts (the website fund's count). Only in a put-gate week.
    if trend_week and trend_week.get("csp_gate"):
        import trend
        mt_slots     = trend.slots(net_liq or fund_budget)
        target_fills = max(0, mt_slots - active_wheel_count - open_csp_count)
        log.info(f"  🚢 Trend filter sizing: {mt_slots} slot(s) at net liq "
                 f"${(net_liq or 0):,.0f} → {target_fills} open "
                 f"({active_wheel_count} wheel + {open_csp_count} open CSP)")

    # Spare-cash top-up (opt-in, v5.2.159): after the slots fill, spend what the
    # sweep would park on more contracts of this week's puts, then one more ranked
    # name. Weekly/monthly-in-window CSP weeks only: not the trend filter (the
    # website fund's sizing is the rule there), not a monthly week outside its entry
    # window, never a preview. On an all-wheel week (no slots) it still runs, so the
    # premium from the covered calls can open a put — Lyle's IREN week.
    topup_on = (bool(settings.get("csp_topup_enabled", False)) and not dry_run
                and not trend_week and not (monthly and not monthly["in_window"]))

    if target_fills <= 0 and topup_on:
        log.info(f"  ➕ No open CSP slots ({active_wheel_count} wheel + {open_csp_count} open CSP) "
                 f"— spare-cash top-up may still open a put")
    if target_fills <= 0 and not topup_on:
        log.info(f"  ✅ No remaining CSP slots to fill "
                 f"({active_wheel_count} wheel + {open_csp_count} open CSP = {num_positions} cap)")
        result = {
            "positions": [], "raw_targets": [], "filtered_count": 0,
            "monthly": {k: str(v) for k, v in monthly.items()} if monthly else None,
            "effective_budget": effective_budget, "target_fills": 0, "num_positions": num_positions,
            "total_premium": 0,
            "total_capital": 0, "compound_enabled": compound_enabled,
            "cash_account": cash_account, "buying_power": buying_power,
            "already_open_put_tickers": already_open_puts,
            "executed": not dry_run,
        }
        if not dry_run:
            # No CSPs to fill this week. If the prior state is from an EARLIER week,
            # clear the stale CSP fields so the Discord weekly post + Trade-History
            # "Current Week" view don't resurface last week's executions/positions.
            # But if it's from THIS week — a re-run after the slots were already
            # filled — PRESERVE them so the week's trades aren't wiped; just refresh
            # run_date. Must happen BEFORE _write_weekly_pnl, which re-loads state to
            # build the Discord "This Week's Trades" section from state["executions"].
            from trader import _same_week
            state = _load_state()
            if not _same_week(state.get("run_date")):
                state["positions"]     = []
                state["executions"]    = []
                state["filled_count"]  = 0
                state["total_premium"] = 0
            state["run_date"]      = datetime.now().isoformat()
            with open(STATE_FILE, "w") as f:
                json.dump(state, f, indent=2)
            _write_weekly_pnl(0.0, context, manual=manual)
        return result

    # Grab the FULL ranked pool (not just the top 10) so the trader has real
    # fallback depth. In weeks where the top ranks are gutted by wheel-exit
    # skips + illiquid/oversized names, a shallow pool under-fills even though
    # dozens of names qualify (v5.2.55 under-fill: 52 qualified, only 10 seen).
    if trend_week:
        # The website's frozen ranking, not today's screen: the snapshot's names,
        # in its order (put bid / strike), minus Settings → Excluded Tickers.
        import trend
        excluded = {t.strip().upper() for t in settings.get("excluded_tickers", []) if t and t.strip()}
        all_targets = trend.targets(trend_week, excluded)
        log.info(f"  🚢 Trend filter: {len(all_targets)} snapshot candidate(s), "
                 f"Friday {trend_week.get('observation_date')} ranking")
    else:
        all_targets = get_top_targets(None)
    filtered_targets = [t for t in all_targets if t["ticker"] not in skip_tickers]

    # Subtract capital committed by CSPs opened in EARLIER runs this week so a re-run
    # sizes new CSPs against the REMAINING capital, not the full budget — otherwise the
    # new puts stack on top of the open ones and blow past net_liq into margin (v5.2.60:
    # a re-run deployed $250,950 of CSPs against a $198k net_liq). effective_budget is
    # left untouched (the cash sweep subtracts its own live CSP read); only the SIZING
    # budget is reduced. Cash accounts already exclude open-CSP cash from BuyingPower,
    # so subtracting again would double-count → only margin/compound needs this.
    open_csp_capital  = context.get("open_short_put_capital", 0.0) or 0.0
    csp_sizing_budget = effective_budget if cash_account \
                        else max(0.0, effective_budget - open_csp_capital)
    if open_csp_capital and not cash_account:
        log.info(f"  💵 Sizing budget ${csp_sizing_budget:,.0f} = effective ${effective_budget:,.0f} "
                 f"− ${open_csp_capital:,.0f} open-CSP capital (re-run safety)")
    # YRVI-MT: this morning's QQQ sale settles T+1, and the website fund can't put
    # it behind today's puts — held back here (on a cash account that may also be
    # out of Buying Power already; the double count only sizes smaller).
    mt_hold_back = context.get("mt_park_sale_proceeds") or 0.0
    if mt_hold_back:
        csp_sizing_budget = max(0.0, csp_sizing_budget - mt_hold_back)
        log.info(f"  🚢 Sizing budget ${csp_sizing_budget:,.0f} — excludes ${mt_hold_back:,.0f} "
                 f"of QQQ sold this morning (unsettled)")

    if trend_week:
        # The website fund's sizing: max(2, NAV/$50k) slots in all, less the wheel
        # holdings and open puts; one contract per pick first, then balanced, with
        # a $100k-per-ticker cap.
        import trend
        positions    = trend.size(filtered_targets, csp_sizing_budget, target_fills)
    else:
        log.info(f"  🔢 Filling {target_fills} CSP slot(s)  "
                 f"({active_wheel_count} wheel + {open_csp_count} open CSP already deployed)")
        # No slots (all-wheel week reaching here only for the top-up): size nothing —
        # size_all would still size its #1 name with num_positions=0.
        positions    = (size_all(filtered_targets, budget=csp_sizing_budget,
                                 num_positions=target_fills) if target_fills > 0 else [])

    total_capital = sum(p.get("capital_used", 0) for p in positions)

    # ── Budget audit (durable, one line) ─────────────────────────
    # Prints every component so a bad budget is diagnosable even if container logs
    # rotate. reserved_capital < 0 would inflate the budget ABOVE net_liq — flag it.
    if net_liq and net_liq > 0 and compound_enabled and not cash_account:
        log.info(f"  🧾 Budget audit: net_liq=${net_liq:,.0f}  reserved=${reserved_capital:,.0f}  "
                 f"open_csp=${open_csp_capital:,.0f}  effective=${effective_budget:,.0f}  "
                 f"sizing=${csp_sizing_budget:,.0f}  → deployed=${total_capital:,.0f}")
    if reserved_capital < 0:
        log.warning(f"  ⚠️  reserved_capital is NEGATIVE (${reserved_capital:,.0f}) — this inflates "
                    f"the CSP budget ABOVE net_liq; check the wheel-check reserved computation")

    # ── Hard safety cap at NET-LIQ (independent of the budget calc) ──
    # New CSP collateral + already-open CSP collateral + wheel capital must never
    # exceed the account value. If a miscomputed budget let the sizer deploy past
    # net_liq, trim contracts (largest CSPs first) so the account is never
    # over-secured on margin. deployable = net_liq − reserved − already-open CSPs.
    if net_liq and net_liq > 0:
        deployable = max(0.0, net_liq - reserved_capital - open_csp_capital)
        if total_capital > deployable + 1.0:
            overflow = total_capital - deployable
            for p in sorted((x for x in positions if x.get("action_type", "CSP") == "CSP"),
                            key=lambda x: x["capital_used"], reverse=True):
                if overflow <= 1.0:
                    break
                cost_per = p["strike"] * 100.0
                drop     = min(p["contracts"], math.ceil(overflow / cost_per))
                if drop <= 0:
                    continue
                p["contracts"]    -= drop
                p["capital_used"]  = p["contracts"] * cost_per
                p["premium_total"] = round(p["contracts"] * p["premium"] * 100, 2)
                overflow          -= drop * cost_per
            positions = [p for p in positions if p.get("action_type", "CSP") != "CSP" or p["contracts"] >= 1]
            new_total = sum(p.get("capital_used", 0) for p in positions)
            log.warning(f"  🧢 CSP collateral capped at net-liq deployable ${deployable:,.0f} "
                        f"(net_liq ${net_liq:,.0f} − reserved ${reserved_capital:,.0f} − open_csp "
                        f"${open_csp_capital:,.0f}); trimmed ${total_capital:,.0f} → ${new_total:,.0f}")
            total_capital = new_total

    total_premium = sum(p.get("premium_total", 0) for p in positions)

    base = {
        "monthly":                 {k: str(v) for k, v in monthly.items()} if monthly else None,
        "positions":               positions,
        "raw_targets":             all_targets,
        "filtered_count":          len(all_targets) - len(filtered_targets),
        "effective_budget":        effective_budget,
        "target_fills":            target_fills,
        "num_positions":           num_positions,
        "total_premium":           total_premium,
        "total_capital":           total_capital,
        "compound_enabled":        compound_enabled,
        "cash_account":            cash_account,
        "buying_power":            buying_power,
        "already_open_put_tickers": already_open_puts,
    }

    if dry_run:
        log.info(f"  🟡 [DRY RUN] sized {len(positions)} CSP(s) — no orders placed")
        base["executed"] = False
        return base

    # ── Live execution ────────────────────────────────────────
    from trader import execute_positions
    # Pass the budget the sizer actually planned against, so execution-time strike
    # adjustments are re-checked against the same ceiling instead of the static
    # TOTAL_FUND_BUDGET (which on a compounding account is unrelated to net liq).
    results = execute_positions(positions, extra_targets=filtered_targets,
                                target_fills=target_fills, status_callback=progress_callback,
                                budget=max(0.0, effective_budget - mt_hold_back),
                                topup_spare=(_topup_spare_fn(effective_budget, context)
                                             if topup_on else None))

    filled      = [r for r in results if r.get("status") in ("filled", "dry_run", "partial_fill")]
    csp_premium = sum(r.get("premium_collected", 0) for r in results)
    total_realized = _write_weekly_pnl(csp_premium, context, fund_budget=effective_budget,
                                        net_liq=net_liq, manual=manual)

    log.info(f"✅ CSP pipeline done — {len(filled)}/{target_fills} fills  "
             f"CSP ${csp_premium:,.0f}  CC ${context.get('cc_premium', 0.0):,.0f}  total ${total_realized:,.0f}")

    base.update({
        "executed":      True,
        "results":       results,
        "fills":         len(filled),
        "csp_premium":   round(csp_premium, 2),
        "total_realized": total_realized,
    })
    return base


# ── Full Monday sequence (wheel check → CSP pipeline) ──────────

def _sell_park_before_run(dry_run: bool = False) -> dict | None:
    """Sell an open cash-sweep position before the wheel check, so its cash joins
    this run's CSP budget. Returns sell_park's result when cash was (or, on a
    preview, would be) freed; None otherwise. Never raises into the run.

    A normal Monday finds nothing: Friday's job already sold it, and those proceeds
    have settled by Monday (T+1). This catches the two cases that leave one open —
    a Friday sell that failed (gateway down, app crash) and a re-run later in the
    week after a Monday that parked cash.

    A park bought TODAY is left alone. Selling it would be a same-day round trip (a
    day trade), and a park is only bought once every option slot has filled, so a
    same-day re-run has nothing to put the cash into anyway.
    """
    try:
        cp = _load_state().get("cash_park") or {}
        if cp.get("status") != "open" or not cp.get("shares"):
            return None
        if str(cp.get("buy_date") or "")[:10] == date.today().isoformat():
            log.info(f"  🅿️  Cash sweep: {cp.get('instrument')} park was bought today — "
                     f"left open (no same-day round trip); the end-of-week job sells it")
            return None
        log.info(f"  🅿️  Cash sweep: selling the open {cp.get('instrument')} park "
                 f"({cp.get('shares')} sh, bought {str(cp.get('buy_date'))[:10]}) "
                 f"so its cash backs this run's puts")
        from cash_park import sell_park
        result = sell_park(dry_run=dry_run)
    except Exception as e:
        log.error(f"❌ Cash sweep sell before run failed (non-fatal): {e}", exc_info=True)
        return None
    # "dry_run" covers both the preview and a live run with the Settings Dry Run
    # toggle on. Anything else freed nothing: reconciled_none means IBKR held no
    # shares, and a failure leaves the position open for the end-of-week job.
    return result if result and result.get("status") in ("sold", "dry_run") else None


def _mt_park_before_run(trend_week: dict, dry_run: bool = False) -> dict | None:
    """YRVI-MT 🚢 QQQ park, before the wheel check. While the park gate is on the
    QQQ is HELD across weeks (the after-run buy only adds to it). When the gate is
    off, ALL of it is sold — the website fund's rule — and the proceeds are held
    back from today's puts. Returns sell_park's result when shares were (or, on a
    preview, would be) sold; None otherwise. Never raises into the run."""
    try:
        cp = _load_state().get("cash_park") or {}
        if cp.get("status") != "open" or not cp.get("shares"):
            return None
        if trend_week.get("park_gate") and (cp.get("instrument") or "").upper() == "QQQ":
            log.info(f"  🚢 Trend filter: park gate ON — holding {cp.get('shares')} "
                     f"{cp.get('instrument')} across weeks")
            return None
        if trend_week.get("park_gate"):
            # A cash-sweep park from before the box switched tracks (e.g. SGOV):
            # MT only ever holds QQQ, so clear it out like a gate-off week.
            log.info(f"  🚢 Trend filter: selling the {cp.get('instrument')} park left from the "
                     f"cash sweep — the trend filter parks only QQQ")
            from cash_park import sell_park
            result = sell_park(dry_run=dry_run)
            return result if result and result.get("status") in ("sold", "dry_run") else None
        why = "puts gate open" if trend_week.get("csp_gate") else "cash week"
        log.info(f"  🚢 Trend filter: park gate OFF ({why}) — selling all {cp.get('shares')} "
                 f"{cp.get('instrument')}; proceeds settle T+1, so they don't fund today's puts")
        from cash_park import sell_park
        result = sell_park(dry_run=dry_run)
    except Exception as e:
        log.error(f"❌ MT park sale failed (non-fatal): {e}", exc_info=True)
        return None
    return result if result and result.get("status") in ("sold", "dry_run") else None


def run_monday(dry_run: bool = False, progress_callback=None,
               account_summary: tuple = None, manual: bool = False,
               client_id: int = None, phase_callback=None) -> dict:
    """
    THE Monday sequence, for every caller: reconcile → sell a leftover cash-sweep
    park → wheel check → CSP pipeline → cash sweep, with the wheel check's
    in-memory results driving the pipeline.

    dry_run=True  → faithful preview, places no orders (Run Screener)
    dry_run=False → live execution: sells shares, writes CCs, opens CSPs
    manual=True   → tag the Discord weekly-results post as a manual Run Now.
    client_id     → IBKR client id for the wheel check. Defaults to the API's
                    PREVIEW id; the scheduler passes its own (see below).
    phase_callback→ optional fn(name) called at each phase boundary, for a caller
                    driving a live status feed.

    scheduler.run_pipeline used to reimplement this sequence rather than call it,
    and the two drifted: the reconcile was added here in v5.2.78 and never
    reached the scheduled job at all, so for six versions the one run that trades
    unattended every week was the one run still trading on a stale state.json.
    Nobody noticed, because the alert that would have said so only existed on the
    path that had the reconcile. If you add a step to the Monday workflow, it goes
    HERE — that is the entire point of this function.
    """
    from wheel_manager import run_wheel_check

    # Client ids are separated on purpose: a Run Now clicked while the scheduled
    # 9:55 job is still working must not collide with it on the same id.
    # IBKR_CLIENT_ID_WHEEL (2) belongs to the scheduler, PREVIEW (4) to the API.
    client_id = IBKR_CLIENT_ID_PREVIEW if client_id is None else client_id

    def _phase(name: str) -> None:
        if phase_callback:
            try:
                phase_callback(name)
            except Exception:
                pass

    mode = "DRY RUN" if dry_run else "LIVE"
    log.info("\n" + "=" * 65)
    log.info(f"🗓️  MONDAY RUNNER [{mode}] — {datetime.now(PST).strftime('%Y-%m-%d %H:%M %Z')}")
    log.info("=" * 65)

    _phase("reconcile")
    reconcile = _reconcile_before_run(dry_run=dry_run)

    # YRVI-MT 🚢: the week's trend decision is the website's frozen Friday snapshot.
    # Without a valid one on the entry day it is a calls-only week, like the website
    # fund (from 12/21/2026): the wheel's covered calls are still written, but no new
    # puts open and the QQQ park is left alone, since the week's gates are unknown.
    # Any other day (a mid-week Run Now on another week's snapshot) trades nothing.
    trend_week = None
    import trend
    if trend.active(get_settings()):
        _phase("trend snapshot")
        trend_week = trend.fetch_snapshot(preview=dry_run)
        if not trend_week["ok"] and trend.calls_only(trend_week, preview=dry_run):
            trend_week = trend.calls_only_week(trend_week)
            if not dry_run:
                _discord_alert(
                    f"🚢 **YRVI-MT** {trend.describe(trend_week)}. The website's YRVI-MT "
                    "fund does the same: its covered calls don't need the Friday plan.")
        log.info(f"🚢 Trend filter: {trend.describe(trend_week)}")
        if not trend_week["ok"] and not trend_week.get("calls_only"):
            if not dry_run:
                _discord_alert(
                    f"🚢 **YRVI-MT** No trades today — {trend.describe(trend_week)}. "
                    "The MT week trades only on its entry day, like the website fund.")
            return {"dry_run": dry_run, "wheel": {}, "csp": {}, "cash_park": None,
                    "cash_park_sale": None, "reconcile": reconcile, "trend": trend_week,
                    "skipped": "trend_snapshot_unavailable"}

    # Sell a parked cash-sweep position left over from an earlier day, so its cash
    # backs this run's puts instead of sitting in QQQ/SGOV (stock has no loan value
    # in a cash/IRA account, so a park is collateral the puts can't use).
    _phase("cash sweep sell")
    if trend_week and trend_week.get("calls_only"):
        park_sale = None   # gates unknown: the QQQ park is neither sold nor added to
    else:
        park_sale = (_mt_park_before_run(trend_week, dry_run=dry_run) if trend_week
                     else _sell_park_before_run(dry_run=dry_run))

    # Hand the reconciled holdings straight to the wheel check, rather than
    # letting it re-read state.json — which on a preview would be the stale file,
    # since the reconcile's own write happens under a flag the preview shares.
    # None on error or on the bail, which correctly falls back to stored state.
    _phase("wheel check")
    wheel = run_wheel_check(dry_run=dry_run, client_id=client_id,
                            holdings_override=reconcile.get("holdings"),
                            progress_callback=progress_callback)
    log.info(f"✅ Wheel check done — freed ${wheel.get('freed_capital', 0):,.0f}  "
             f"reserved ${wheel.get('reserved_capital', 0):,.0f}  "
             f"skip {wheel.get('skip_tickers') or 'none'}")
    # Kept apart from the wheel's freed_capital (which Discord and the Run Now
    # banner label as share-sale proceeds); the budget and the sweep add both.
    if park_sale and trend_week:
        # The website fund can't spend a QQQ sale's proceeds on the same day's puts
        # (they settle T+1), so neither does a box: held back from today's CSP budget.
        wheel["mt_park_sale_proceeds"] = park_sale.get("proceeds") or 0.0
        wheel["park_sold"]             = True
    elif park_sale:
        wheel["park_proceeds"] = park_sale.get("proceeds") or 0.0
        wheel["park_sold"]     = True
    if trend_week:
        wheel["trend"] = trend_week

    _phase("CSP pipeline")
    csp   = run_csp_pipeline(wheel, dry_run=dry_run,
                             progress_callback=progress_callback,
                             account_summary=account_summary, manual=manual)

    # Systemic market-data failure. Lived only in scheduler.run_pipeline, so a
    # Run Now that placed nothing because the data farms were down said nothing —
    # exactly the asymmetry this consolidation is meant to end. A preview never
    # reaches it: it returns before `results` exists.
    if not dry_run:
        results    = csp.get("results") or []
        actionable = [r for r in results if r.get("status") not in
                      ("skipped_contract_size", "skipped_delta")]
        if actionable and all(r.get("status") == "failed_market_data" for r in actionable):
            _discord_alert(
                "⚠️ **YRVI** All candidates failed market data — no trades placed.\n"
                "Check IB Gateway → data farm connections and paper account market "
                "data subscriptions."
            )

    # Cash sweep — park the week's undeployed remainder (no-op unless enabled in
    # Settings). On a dry run it only reports what it would do. Never breaks the run.
    park = None
    try:
        from cash_park import maybe_buy_park
        park = maybe_buy_park(csp, wheel, dry_run=dry_run)
    except Exception as e:
        log.error(f"❌ Cash sweep buy error (non-fatal): {e}", exc_info=True)

    return {"dry_run": dry_run, "wheel": wheel, "csp": csp, "cash_park": park,
            "cash_park_sale": park_sale, "reconcile": reconcile, "trend": trend_week}
