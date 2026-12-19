# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Is

An automated Python algorithmic options trading system for the **You Rock Volatility Income Fund**. It generates weekly income by selling cash-secured puts (CSPs) and, after assignment, selling covered calls (the wheel strategy) through Interactive Brokers.

## Running the System

```bash
source venv/bin/activate

# Start scheduler (production — runs indefinitely)
python scheduler.py

# Run full pipeline once immediately (screener → sizer → trader)
python trader.py

# Manual wheel operations
python wheel_manager.py detect   # run assignment detection now
python wheel_manager.py check    # run wheel check (stop loss + CC) now

# Run daily risk monitor now
python risk_manager.py

# Background daemon
nohup python scheduler.py > nohup.out 2>&1 &
```

**Monitor execution:**
```bash
tail -f trade_log.txt        # CSP execution details
tail -f wheel_log.txt        # Wheel check and assignment logs
tail -f risk_log.txt         # Daily risk monitor logs
tail -f cash_park_log.txt    # Cash sweep buy/sell
tail -f scheduler_log.txt    # Scheduler process log (its own lines + library output)
tail -f api_log.txt          # Dashboard/api process log (incl. IBKR connection chatter)
cat state.json               # Full system state (see schema below)
```

Logging is configured in `log_setup.py` (v5.2.110). Each module owns a rotating
file (25 MB × 6 backups) via `get_logger(name, filename)`, so its lines land there
regardless of import order; entry points call `configure_root(filename)` once for
the console plus a per-process log, which is where library output (ib_insync,
apscheduler, uvicorn) goes. Module lines still propagate, so a process log remains
a complete view of that process. Never point a handler at `/app/<log>.txt`
directly — it is a symlink into `/data` and rotation would rename the link.

## Weekly Schedule

| Day/Time (PST) | Job | Module |
|---|---|---|
| Saturday 8:00AM | Assignment detection | `wheel_manager.detect_assignments()` |
| Saturday 6:00PM | Screener preview | `screener` + `position_sizer` |
| Monday 9:55AM | Reconcile vs IBKR → sell leftover cash-sweep park → wheel check → CSP pipeline → cash sweep (one chained job) | `scheduler.run_pipeline()` → `monday_runner.run_monday()` |
| Tue–Thu 9:00AM | Daily risk monitor | `risk_manager.run_daily_monitor()` |
| Thu/Fri 12:30PM | Cash-sweep sell (last trading day only) | `cash_park.sell_park()` |

## Architecture

```
config.py          → All fund parameters, IBKR credentials, API keys
screener.py        → Fetches CSP candidates from Render API, filters + scores them
tenor.py           → `option_tenor` (weekly | monthly; monthly only with csp_only_mode = YRVI-CSP-M): monthly expiry, entry window, next entry
trend.py           → YRVI-MT 🚢 trend filter: fetches the website's frozen Friday snapshot (/api/targets/csp?strategy=YRVI-MT — gates + ranked candidates); no valid snapshot on the entry day = calls-only week (covered calls, no puts, QQQ untouched; v5.2.171)
tracks.py          → Named strategy tracks (YRVI / SL / CSP / CSP-M / MT 🚢) — DERIVED from settings via pins, never stored
position_sizer.py  → Allocates capital across up to 5 positions (accepts budget override)
trader.py          → IBKR CSP execution: qualify → liquidity check (spread + OI-notional floor) → limit/market escalation
wheel_manager.py   → Assignment detection, screener-based exits, ~0.20-delta covered call execution (prefers nearest strike ≥ cost basis; writes below-cost CC instead of force-selling underwater holdings; keeps holdings through earnings by default)
risk_manager.py    → Daily price checks, stop loss alerts, weekly P&L tracking
cash_park.py       → Optional cash sweep: Monday buys the week's undeployed remainder in QQQ/SGOV (fractional via cashQty; capped at settled cash + 10% net-liq; only when all option slots filled), sells it on the week's last trading day
scheduler.py       → APScheduler orchestration for all jobs
nav_history.py     → Net Liq history for the Dashboard's Yahoo-style period chart (/data/nav_history.json, keyed by IBKR account id): recorded on every api IBKR read + a 5-min market-hours reader thread; past days are never rewritten; display cache only. Gaps fill from IBKR Flex daily NAV (v5.2.165): flex_nav_query_id (+ optional flex_nav_token, else flex_token — a login with live AND paper has a token per account) — a SEPARATE query (NAV-in-Base section, last 365 days) — never the Reconciler's trades query, whose year-long period could rewrite ytd_tracker. Runs at api start + once per ET day (an error retries after 30 min); adds missing days only; POST /api/account-history/backfill runs it now
state.json         → Persisted system state (see schema below)
```

### IBKR Client IDs

Each module connects with a distinct client ID to allow concurrent connections:
- `trader.py` → `IBKR_CLIENT_ID` (=1)
- `wheel_manager.py` → `IBKR_CLIENT_ID_WHEEL` (=2)
- `risk_manager.py` → `IBKR_CLIENT_ID_RISK` (=3)

### state.json Schema

```json
{
  "run_date":      "ISO timestamp of last CSP execution",
  "positions":     [...],        // sized positions from position_sizer
  "executions":    [...],        // CSP order results from trader
  "filled_count":  5,
  "total_premium": 4088,

  "wheel_holdings": [            // stock positions being wheeled
    {
      "ticker":             "OKLO",
      "shares":             800,
      "assigned_strike":    60.00,         // TRUE strike-weighted avg cost = Σ(strike×shares)/Σ(shares), NOT IBKR's premium-netted avgCost
      "tranches": [                        // source of truth for assigned_strike; one entry per CSP assignment batch
        {"shares": 800, "strike": 60.00, "date": "2026-04-25"}
      ],
      "assignment_date":    "2026-04-25",
      "current_cc_strike":  62.00,
      "current_cc_expiry":  "20260501",
      "current_cc_premium": 320.0,
      "cc_contracts":       8,             // contracts actually covered (shares open under a short call)
      "cc_contracts_needed": 8,            // shares // 100; when cc_contracts < needed, cc_status = "partial"
      "weeks_held":         1,
      "cc_status":          "open",  // pending|open|partial|failed|sold_dropped_screener|sold_stop_loss|sold_earnings_this_week|sold_no_viable_cc|sold_csp_only
      "current_price":      62.50,
      "last_checked":       "ISO timestamp"
    }
  ],

  "monday_context": {            // written by wheel_check, read by run_pipeline
    "skip_tickers":    ["OKLO"],
    "freed_capital":   54000.0,
    "cc_premium":      320.0,
    "shares_sold_pnl": -4800.0,
    "wheel_activity":  [         // one entry per holding processed
      {"ticker": "OKLO", "action": "cc_opened", "cc_strike": 62.0,
       "cc_delta": 0.22, "cc_premium": 320.0, "cc_expiry": "20260501"},
      {"ticker": "FOO",  "action": "sold_dropped_screener",
       "shares": 500, "proceeds": 30000.0, "realized_pnl": -2000.0}
    ],
    "updated":         "ISO timestamp"
  },

  "pending_called_away": [   // queued by detect_assignments, drained by the next
                            // _write_weekly_pnl — books call-away P&L exactly once
                            // whether Saturday or Monday's reconcile spotted it
    {"ticker": "BE", "shares": 200, "assigned_strike": 215.0, "cc_strike": 212.5,
     "cc_expiry": "20260904", "stock_pnl": -500.0, "detected": "ISO timestamp"}
  ],

  "weekly_pnl": {
    "week_start":           "2026-04-27",
    "csp_premium":          4088,
    "cc_premium":           320,
    "shares_sold_pnl":      -4800,
    "called_away_pnl":      -500,     // realized stock P&L on shares called away
    "park_pnl":             45,       // cash-sweep realized P&L (0 until sold Fri)
    "total_realized":       -347,
    "unrealized_stock_pnl": 2000,
    "grand_total":          1608
  },

  "cash_park": {                      // optional weekly cash sweep (cash_park.py)
    "instrument":   "QQQ",
    "shares":       12.3456,          // fractional (bought via IBKR cashQty)
    "buy_price":    470.10,
    "cost_basis":   5804.00,
    "buy_date":     "2026-04-27T10:20:00",
    "status":       "open",           // open|sold
    "sell_price":   473.75,           // null until sold
    "realized_pnl": 45.06,            // proceeds − cost_basis (folds into weekly_pnl.park_pnl)
    "last_checked": "ISO timestamp"
  }
}
```

### Monday Data Flow

**`monday_runner.run_monday()` is THE Monday sequence — every entry point calls
it.** The scheduled 9:55 job (`scheduler.run_pipeline`), Run Now and Run Screener
all go through it; the scheduler only owns scheduling (right day? gateway up? the
dashboard status feed, the event loop, top-level failure alerts). **A new step in
the Monday workflow goes in `run_monday`.** It used to be reimplemented in
`scheduler.run_pipeline`, and the two drifted for six versions — the reconcile
was added to `run_monday` in v5.2.78 and never reached the scheduled job, so the
one run that trades unattended every week was the one still trading on a stale
state.json. Merged in v5.2.115.

Callers differ only in what they pass: `client_id` (the scheduler uses
IBKR_CLIENT_ID_WHEEL=2, the API PREVIEW=4, so a Run Now clicked mid-job cannot
collide), `manual` (tags the Discord weekly post), `progress_callback` /
`phase_callback` (live status feed), and `dry_run`.

It runs both halves as ONE chained job (the wheel check's return dict is passed
to the CSP pipeline in memory — no state.json hand-off, so the pipeline can never
start before the wheel check finishes).

```
Step 0 — reconcile (_reconcile_before_run):
  → detect_assignments() re-reads live IBKR positions and rewrites wheel_holdings
    (adopts new assignments, corrects share counts, books call-aways, purges stale
    0-share rows). state.json is a CACHE; IBKR is the source of truth.
  → runs on ALL THREE entry points — the scheduled Monday job, Run Now, and
    Run Screener. It PERSISTS even on Run Screener: "dry run" means places no
    orders, and correcting the cache to match the broker is not a trade.
    ⚠️ So a hand-seeded test holding in state.json is cleared by any of them.
  → hands the reconciled list to the wheel check as holdings_override
  → only bails (leaving state untouched) when IBKR returns NO open positions at
    all AND GrossPositionValue can't confirm the account is genuinely flat

Step 0b — YRVI-MT trend snapshot (trend filter only; trend.active):
  → trend.fetch_snapshot(): the website's frozen Friday decision. A live run needs
    entry_date == today (ET); a preview accepts the upcoming entry day
  → no valid snapshot on the entry day (first trading day of the week; any time on a
    preview) → CALLS-ONLY week (trend.calls_only / calls_only_week, v5.2.171): the wheel
    check still writes covered calls, but both gates are shut (no puts) and the QQQ park
    is neither sold nor bought, with a Discord alert on a live run. The website fund does
    the same from 12/21/2026 (greer #102) — 11/20–12/11/2026 froze no snapshot and it
    wrote no calls for four weeks. A snapshot for ANOTHER day (not_entry_day, e.g. a
    mid-week Run Now) still returns right after the reconcile: no trades
  → otherwise the week rides in the outcome as `trend`, and into the wheel/CSP context:
    the wheel check NEVER sells wheel shares under the trend filter (no screener-drop,
    stop-loss, earnings or no-viable-CC sale; earnings ignored for CCs, below-cost CCs
    allowed, "no CC" keeps the shares as cc_none_kept); the CSP pipeline opens puts only
    when csp_gate is True, from trend.targets() (the snapshot's names in its bid/strike
    order, minus excluded tickers) instead of get_top_targets()

Step 0c — sell a leftover cash-sweep park (_sell_park_before_run):
  → if state.json has an OPEN cash_park bought BEFORE today, sell it (sell_park) so
    its cash backs this run's puts — a park is collateral a cash/IRA account's puts
    can't use (stock has no loan value there). Normal Mondays find nothing (Friday
    sold it). Catches a failed Friday sell and a mid-week re-run.
  → a park bought TODAY is left open: no same-day round trip, and a park is only
    bought once every slot filled, so a same-day re-run has nothing to deploy into
  → proceeds ride in the context as park_proceeds (kept apart from the wheel's
    freed_capital); the CSP budget and the sweep add them like freed_capital
  → P&L: added to this week's weekly_pnl.park_pnl, or queued in pending_park_pnl
    when this week's row doesn't exist yet, and drained by _write_weekly_pnl

Step A — wheel_check (run_wheel_check):
  → call get_all_candidates() to get screener ticker set
  → Step 0b: if csp_only_mode → sell every UNCOVERED holding at market, skip all remaining
             steps (freed_capital += proceeds). Holdings with a live CC are left alone
             (never buy back a CC) — the mode drains as those expire / get called away.
             Ticker is NOT added to skip_tickers, so it can be re-entered as a CSP same run.
  → Step 1: if ticker not in screener (down to wheel-retention mkt-cap floor) → sell at market (freed_capital += proceeds)
  → Step 2: earnings — KEPT through earnings by default (wheel_cc_ignore_earnings_filter=true);
            only sells pre-earnings if that toggle is off
  → Step 3: query IBKR option chain for calls on nearest Friday; prefer nearest strike >= cost basis, delta <= ~0.20
  → Step 4: write the CC. Underwater + no strike >= cost → write ~0.20-delta CC BELOW cost (keep shares),
            unless wheel_sell_when_cc_below_assigned=true → force-sell at market
  → write monday_context to state.json (for the Discord preview / recovery)
    AND return it: skip_tickers, freed_capital, reserved_capital,
    active_wheel_count, cc_premium, shares_sold_pnl, wheel_activity,
    open_short_put_tickers

Step B — run_csp_pipeline(context=wheel_check_result):
  → filter skip_tickers from screener results
  → target_fills = num_positions − active_wheel_count − already-open CSPs
  → size_all(targets, budget=net_liq − reserved_capital + freed_capital)
  → execute CSPs (merges into existing state.json — wheel_holdings preserved)
  → assemble and write weekly_pnl (csp_premium + cc_premium + shares_sold_pnl)
```

> Earlier versions ran these as two cron jobs 5 min apart and the pipeline
> re-read `monday_context` from disk; if a CC-heavy wheel check overran 5 min
> the pipeline read stale context (lost CC premium + over-filled CSP slots).
> Fixed v3.9.18 by chaining them. The dashboard's Run Now (`run_monday`) always
> used this in-memory sequence.

### Order Execution (shared pattern)

All orders — CSPs, covered calls, stop loss sells — use the same escalation:
- Limit @ mid (120s) → limit @ bid proxy (120s) → market with 60s polling loop
- Each leg orders only the still-unfilled REMAINDER and accumulates prior legs' fills
  (incl. a cancelled limit leg's partial), so the market leg can never re-send the full
  quantity — no over-sell / naked position. Partial fills are recorded honestly (true
  filled count + gross premium `fill × 100`), never dropped.

### Key Rules

- Never buy back covered calls
- Stock splits on wheeled shares are detected in detect_assignments from IBKR's own numbers (shares ×r, avgCost ÷r,
  same total cost) and scaled in place by splits.py — tranches, assigned_strike, current_cc_strike, cc_contracts (v5.2.160).
  Never treat a split's extra shares as a new tranche
- Excluded tickers (per-holding Exclude checkbox + Settings "Excluded Tickers") are NEVER traded, adopted, or sold:
  no CSP, no CC, no wheel adoption — enforced in the screener, both adoption paths, the per-holding loop, and risk monitor
- YRVI-MT 🚢 (trend_filter_enabled, wheel only): assigned shares are NEVER sold, and new puts open only in a
  put-gate week from the website snapshot's ranked names (see Step 0b). Covered call = the website rule
  (wheel_manager._pick_mt_call): the call AT the latest assignment strike if its delta ≥ 0.20, else the call
  closest to 0.20 delta among ≤ 0.22 (richer on a tie). Sizing = trend.slots/size: max(2, NAV/$50k) slots
  less wheel + open puts; one contract per pick, then balanced by dollars, $100k cap per ticker. VIX spike rule
  (vix.mt_spike_rule, always on with the track): live VIX > 1.75x the mean of its 50 prior daily closes (IBKR,
  else Yahoo) → puts target 0.10 delta (0.07–0.12 window) and must still pay the Min Bid Yield; fails open.
  The website's YRVI-MT fund (greer yrvi_mt_paper, policy 1a78ed3c since 12/19/2026; was d9f5f77f) runs the same rules — change them together
- Sell shares Monday 9:55AM if: csp_only_mode=true (unconditional, uncovered holdings only),
  OR ticker dropped from screener (below the wheel-retention mkt-cap floor),
  OR stop-loss tripped (if enabled), OR (underwater with no CC ≥ cost AND wheel_sell_when_cc_below_assigned=true)
- CSP-ONLY MODE (csp_only_mode, default OFF) turns off the wheel's second half entirely: assigned shares
  are liquidated at the Monday wheel check and the proceeds redeploy as CSPs in the SAME run via
  freed_capital. It is not an instant sale — assignment lands after Friday's close, so shares are held
  over the weekend. Enforced only in run_wheel_check's per-holding loop (detect_assignments still adopts
  the holding so it stays visible/reconcilable); it runs AFTER the open-CC recovery guard so covered
  shares are never sold out from under a live call
- DEFAULT for underwater holdings: write a ~0.20-delta CC BELOW cost (keep shares + premium) — do NOT force-sell
- DEFAULT through earnings: keep the holding and write the CC (wheel_cc_ignore_earnings_filter=true);
  earnings filter still applies to NEW CSP entries via the Earnings Window setting
- MONTHLY puts (YRVI-CSP-M = csp_only_mode + option_tenor "monthly"): the Render screen ranks each name's NEXT MONTHLY put
  row (`expiry=monthly`, v5.2.147 / greer_project #38; rows are kept only if they expire on tenor.cycle()'s monthly date,
  else it falls back to the weekly screen) with the weekly premium floor, days-to-expiry, 0.21-delta and 5% buffer filters
  dropped (earnings excluded through the monthly expiry, unknown dates fail closed), then the
  trader RE-QUOTES each candidate on the monthly chain (trader._monthly_start → verify_and_adjust_strike). New puts only open
  in the entry window (the first trading day after the third Friday plus one catch-up Monday); otherwise open monthlies
  fill the slots through the normal open-short-put count
- CSP liquidity gate is spread + OI-NOTIONAL floor (OI × strike × 100 ≥ min_oi_notional, default $1M),
  NOT a flat open-interest count — fairer to high-strike names. OR OI ≥ min_oi_order_multiple × the contracts
  being sold (default 5×, 0 = off) — so cheap names aren't held to a $300 stock's dollar floor. One rule
  (`trader._oi_shortfall`) serves both the strike scan and check_liquidity
- TWO delta caps: Settings → Screener Filters → Max Delta (`max_delta`, 0.21) filters Render candidates;
  Liquidity Filters → Trader Max Delta (`trader_max_delta`, 0.22) re-checks LIVE IBKR delta at order time
  (`trader._max_delta`). Screener Max Delta / Min Buffer % / Earnings Window are live settings via
  `screener._filters` (they were dead before v5.2.135)
- EVERY put must pay min_bid_yield_pct (default 1%) of strike at the bid, whatever the spread (v5.2.135). Below
  it, a FOK limit at mid is tried only if mid clears it — never the bid, never market
- Freed capital from share sales is added to that week's CSP deployment budget
- Called-away shares realize stock P&L too. detect_assignments queues it in
  `pending_called_away`; `_write_weekly_pnl` drains and clears that queue, so it
  books once into the week being assembled (not the week it happened, which is
  already closed and posted) no matter which detection pass found it
- Sold tickers are skipped in the same week's CSP screener
- Daily monitor (Tue–Thu) alerts if a ticker drops from screener mid-week
- YRVI-MT 🚢 QQQ park (trend filter; independent of the cash-sweep toggle, always QQQ): park-gate week →
  maybe_buy_park puts ALL spare cash in QQQ and ADDS to the held position (margin: minus the QQQ already held,
  98% ceiling kept; no 10% / unfilled-slot cap). Gate off → monday_runner._mt_park_before_run sells ALL of it
  and holds the proceeds back from that day's CSP budget (unsettled, like the website fund). The Thu/Fri
  sell job skips MT boxes; the wheel never adopts QQQ there
- Positions per $50k (positions_per_50k, opt-in, default OFF, v5.2.170): the website funds' slot rule in place of
  the fixed num_positions — one put slot per $50k of net liq, never fewer than 2 (trend.slots, the count YRVI-MT
  uses), recomputed each Monday in monday_runner.run_csp_pipeline after net liq is known; the budget is still split
  evenly. Never reopens slots a monthly-out-of-window or trend-gate week closed. Lets a box match its website fund
  (which from 2027 starts at $250k = 5 slots)
- Spare-cash put top-up (csp_topup_enabled, opt-in, default OFF, v5.2.159): inside trader.execute_positions,
  after EVERY slot filled, spend cash_park.spare_cash's figure (what the sweep would park, + this week's
  premium) on more contracts of this run's filled puts (round-robin, rank order, same strike/expiry, each
  re-checked: live delta, market data, check_liquidity on the new total), then ONE more ranked name if a
  contract still fits (works on an all-wheel week). Merges into the same result / trade_log row / position
  (all ticker-keyed — a second row would overwrite the first). Not on trend filter, monthly outside the
  entry window, preview or Dry Run. The sweep then parks the rest
- Cash sweep (opt-in, default OFF) parks the week's undeployed remainder in QQQ (default) or SGOV
  after the Monday option workflow, then sells it on the week's last trading day (Fri, or Thu when
  Fri is a holiday). Any Monday run / Run Now also sells a park left open from an EARLIER day before
  the wheel check, so a failed Friday sell or a re-run doesn't leave that cash out of the puts. Buy = min(remainder [+ this week's premium if enabled], settled cash, 10% net-liq)
  — the settled-cash cap means it NEVER uses margin. On MARGIN accounts collateral + stock + park is also
  held to 98% of net liq (MARGIN_SWEEP_CEILING), so normal option mark moves don't tip the deployed gauge over 100%. Skipped (with a Discord alert) if any option slot
  went unfilled that week, so a broken Monday run isn't masked by parking idle cash. Fractional via cashQty.
- Updates are REFUSED while a trading run is live (manual Run Now or the scheduled Monday run's
  /data/run_progress.json) — the rebuild restarts the scheduler and would kill the run partway (v5.2.141).
  That feed only clears itself when the run ends, so the scheduler clears a leftover executing:true at
  boot (with a Discord "run interrupted — Run Now" alert), and /api/run-status ignores a feed idle > 60 min
- Run Screener's last result is saved to /data/last_screener.json (a UI cache, not trading state) and
  served by GET /api/screener/last with `running_since`, so This Week shows it on return and follows a
  preview still running server-side. A concurrent /api/screener gets 409 (v5.2.145)
- Dashboard (v5.2.164) is the plain-English view for non-traders (account value + period chart, My Fund, This Week %
  + 52-week what-if, "How it adds up" which must always tie to Net Liq via its balancing line). The operator view
  (IBKR tiles, Capital Deployed, holdings table) moved unchanged to the Fund Tracking tab (/fund-tracking)
- All operational alerts are persisted in-app (/data/alerts.json) AND sent to Discord via the single
  _send_discord_alert chokepoint in api.py; the dashboard bell reads GET /api/alerts (per-box, standalone)

## Key Configuration (config.py)

```python
IBKR_PORT           = 4002    # IB Gateway: 4002 = paper, 4001 = live
TOTAL_FUND_BUDGET   = 250_000
TARGET_PER_POSITION = 50_000
MAX_PER_POSITION    = 70_000
NUM_POSITIONS       = 5
STOP_LOSS_PCT       = 0.10    # 10% below assignment strike
```

**IB Gateway must be running** on `127.0.0.1:4002` (paper) or `:4001` (live). These are IB Gateway ports — TWS uses different ports (7497/7496).

## Dependencies

Python 3.13 + venv. Key packages: `ib_insync`, `apscheduler`, `requests`, `pandas`, `numpy`, `python-dotenv`, `nest_asyncio`.

```bash
pip install ib_insync apscheduler requests pandas numpy python-dotenv python-dateutil tzlocal nest_asyncio
```

## No Test/Lint Framework

Pure operational code. Validate changes via `state.json` and log files after a dry-run execution (`DRY_RUN = True` in `trader.py`).
