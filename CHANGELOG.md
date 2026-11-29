## [5.2.163] — 2026-11-29

### Fixed
- **Re-running `setup_docker.sh` put the IB Gateway back on an old TWS version.** The setup script built with a plain `docker compose up -d --build`, which takes the gateway's base image from Docker's local copy, the one the box first downloaded. The dashboard Update builds with `--pull` but never refreshed that copy. So on Nov 24 a setup re-run on the live box rebuilt its gateway from April's TWS 10.46.1d instead of 10.52.1d, and IBKR then warned that 1046 is desupported on Dec 15, 2026. The setup script now pulls the latest gateway base and builds the gateway with `--pull` before starting everything, and the dashboard Update also refreshes the local copy. With no network, both fall back to the cached base with a warning. To move a box that's already on the old version, run Update from the dashboard (approve IB Key 2FA on live).

## [5.2.160] — 2026-11-21

### Fixed
- **A stock split on wheeled shares was treated as a new assignment.** IBKR adjusts a split itself: the position goes from 100 to 800 shares and its average cost drops 8×, and short options are converted. But the app's own cost basis (`tranches` / `assigned_strike`) didn't change. So the Saturday reconcile read an 8-for-1 split as "+700 shares assigned" and left the assigned price about 8× above the market. That broke the covered-call floor and realized P&L, and with "sell when no CC above cost" turned on it would have sold the shares at market. The reconcile now recognizes a split from IBKR's own numbers: the share count changes by a factor while the average cost changes by the inverse, so the total cost stays the same. It then scales the tranches, the assigned price and an open covered call's strike and contract count to the post-split terms, and posts "✂️ Stock split on wheeled shares" to Discord. A real assignment never matches this, because buying shares changes the total cost. If a put left open across a split is assigned at its pre-split strike, the shares are booked as before, but Discord gets a "check the basis" warning. Found after SanDisk's 8-for-1 split on Nov 20 hit the website's paper funds; no live box held SNDK.

## [5.2.159] — 2026-11-11

### Added
- **Sell more puts with spare cash before parking it** (Settings → Cash Sweep, off by default). Asked for by Lyle: on Nov 9 his box parked $20,305 in QQQ when that cash, mostly the week's premium, would have covered a 4th ALAB contract. When on, after every slot fills, the Monday run takes the cash the sweep would park plus this week's CSP and covered-call premium. It first sells extra contracts of the puts it just opened, one at a time across them, best-ranked first. Then, if a whole contract of a ranked name still fits, it opens one more put. This also works in a week of only covered calls. Whatever's left goes to the sweep as before. Every extra contract gets the same live delta, spread, bid-yield and open-interest checks as a regular put, and a failed check leaves that cash to the sweep. It never uses margin: settled cash must cover every open put, and a margin account keeps 2% of net liq free. It doesn't run on the Trend Filter track, outside a monthly entry window, on a preview or on Dry Run. Discord shows the extra contracts as "(+1 from spare cash)".

## [5.2.158] — 2026-11-03

### Fixed
- **Monthly puts disappeared from the dashboard a week after they opened.** On CSP Monthly (YRVI-CSP-M), the Mondays between entries have nothing new to sell, and that run cleared the week's positions, so the Open Positions cards went blank while the puts were still open. The dashboard now rebuilds those cards from the trade log until the puts expire. With IBKR connected, a put you bought back early drops off. The Discord weekly post and Trade History "Current Week" are unchanged.

## [5.2.157] — 2026-10-29

### Changed
- **The Ride the Wave track is now called YRVI, not YRVI-26.** The "-26" was the fund's 2026 launch year and has been dropped everywhere on the website. The dashboard track badge and the Discord post footer now say YRVI. Nothing about the track's settings changes, and picking a track works the same way.

## [5.2.156] — 2026-10-23

### Fixed
- **This Week's empty-plan message on the Trend Filter.** A Trend Filter preview with no puts said "screener returned 0 qualified targets", which blamed the screen. It now says why: no website snapshot this week (so no MT trades), the trend gate is closed (a QQQ park week or a cash week), or none of the snapshot's names fit the open slots and budget.

## [5.2.155] — 2026-10-23

### Fixed
- **Switching from the Trend Filter to CSP Only or CSP Monthly left the trend filter switched on.** It had no effect (CSP-only mode overrides it), but the setting stayed on behind the scenes and the page showed unsaved changes after switching back. Both CSP tracks now set it off when picked. Existing CSP boxes are unaffected; the setting already defaults to off.

## [5.2.154] — 2026-10-22

### Added
- **🚢 Trend Filter (YRVI-MT) is now a selectable strategy track.** It runs the same rules, on the same frozen Friday snapshot, as the website's YRVI-MT fund:
  - new puts only in a week when SPY closed at or below its 50-day average, ranked by highest bid yield;
  - in an uptrend, spare cash holds QQQ across weeks, sold in full when the uptrend gate turns off;
  - assigned shares are wheeled and never sold, using the website's covered-call strike rule;
  - sizing = max(2, net liq ÷ $50k) slots, $100k per ticker;
  - no valid snapshot means no MT trades that week.
- **VIX spike rule for MT puts.** At the Monday run, if the live VIX is above 1.75× the average of its last 50 daily closes, new puts target ~0.10 delta (0.07–0.12) and still have to pay the Min Bid Yield. On weekly puts that usually means no new puts that week, which is the point in a crash. It's a ratio, so a high-but-steady VIX doesn't trigger it. The history comes from IBKR, or Yahoo if IBKR doesn't have it, and the rule fails open. The website fund uses the same rule.
- **Settings:** with the Trend Filter on, a panel shows this week's gates from the website snapshot (puts open / QQQ park / cash, or "no valid snapshot") and warns if the Monday run time isn't 10:00 AM PT, the website fund's 1:00 PM ET entry.
- **This Week:** a 🚢 Trend Filter card in the preview, MT wording on the cash-sweep card, and a Run Now banner note when a week was skipped for want of a snapshot.
- **Help:** a Trend Filter section.

### Changed
- A box switching to the Trend Filter with a non-QQQ cash-sweep park open (e.g. SGOV) sells it at the next Monday run; the trend filter only parks QQQ.

## [5.2.153] — 2026-10-22

### Added
- **YRVI-MT 🚢 covered calls use the website fund's strike rule.** On the Trend Filter track the weekly call is the one **at** the latest assignment strike when its delta is at least 0.20 (shares get called away at what they cost). Otherwise it's the call closest to 0.20 delta among those at or under 0.22, with the higher premium winning a tie. This replaces the usual "lowest strike at or above the premium-netted cost" rule for MT only. A scan that never reached a ≤0.22-delta call keeps the shares and retries next week rather than writing a deep call.
- **YRVI-MT sizing matches the website fund.** Slots = max(2, net liq ÷ $50,000), less wheel holdings and open puts (the Number of Positions setting doesn't apply on this track). The first picks in the snapshot's ranking get one contract each, then extra contracts go one at a time to whichever pick has the least money in it, with at most $100,000 of put notional per ticker. Checked against the website's allocation code: identical contract counts.
- Still inert for every box until the Trend Filter card leaves "Coming soon".

## [5.2.152] — 2026-10-22

### Added
- **YRVI-MT 🚢 holds QQQ across weeks, all or nothing.** On the Trend Filter track, a week whose Friday snapshot has the park gate on (SPY and QQQ above their 50-day averages, QQQ above its 200-day) puts all spare cash into QQQ after the Monday run and **adds** it to the QQQ already held. There's no end-of-week sale: the Thu/Fri job skips MT boxes. When the gate turns off (a put week or a cash week), the Monday run sells **all** of it before trading. That sale's proceeds are held back from the same day's puts, since they settle the next day, matching the website's YRVI-MT fund.
- The MT park uses the cash-sweep machinery but not its toggle or instrument setting: it's always QQQ. The 10% net-liq / unfilled-slot cap doesn't apply (a park week never has put slots). On a margin account the QQQ already held is subtracted before adding, and the 98% margin ceiling still applies. The cash-account margin-headroom checks are unchanged.
- One position, many buys: each add increases the share count and cost basis (average price), keeps the original buy date, and P&L is booked when it's sold. A week with nothing new to add logs quietly instead of posting to Discord. The wheel never adopts QQQ as an assignment on an MT box, even with the cash sweep off.
- Still inert for every box until the Trend Filter card leaves "Coming soon".

## [5.2.151] — 2026-10-22

### Added
- **YRVI-MT 🚢 puts follow the weekly trend gate.** On the Trend Filter track, new puts open only when Friday's snapshot says SPY closed at or below its 50-day average. In a QQQ-park (uptrend) week or a cash week no new puts open; covered calls on wheel shares still go out. Candidates are the snapshot's names in the website's order (put bid ÷ strike, highest first) minus Settings → Excluded Tickers, instead of the regular screen. The trader re-quotes each on IBKR and applies the usual execution checks (Min Bid Yield, Trader Max Delta, spread, open interest).
- **YRVI-MT never sells assigned shares.** Under the trend filter the wheel check skips every sale path: no sale when a name drops off the screener, no stop loss, no pre-earnings sale (earnings are ignored for covered calls), no forced sale when the only call is below cost (it's written below cost). If no covered call qualifies, the shares are kept uncovered for the week (`cc_none_kept`) instead of sold. That matches the website's YRVI-MT fund, which wheels assigned shares until they're called away.
- Still inert for every box: the Trend Filter card stays "Coming soon" until the QQQ park, sizing and VIX rule ship.

## [5.2.150] — 2026-10-22

### Added
- **YRVI-MT 🚢 reads the website's weekly trend snapshot (`trend.py`).** The website's YRVI-MT fund decides each week on Friday's close and freezes that decision: whether new puts may open (SPY at or below its 50-day average), whether spare cash holds QQQ (SPY and QQQ above their 50-day averages, QQQ above its 200-day), and the ranked candidates. A box on the Trend Filter track now fetches that snapshot right after the Monday reconcile, so the box and the website fund can't disagree about the week.
- **No valid snapshot = no MT trades that week.** If the snapshot is missing, isn't ready, has broken gates, or belongs to a different week, the run stops after the reconcile: no covered calls, no puts, no cash-sweep change, and a Discord alert says why. That's what the website fund does too. A live run (scheduled or Run Now) needs the snapshot's entry day to be today; Run Screener and the weekend preview accept the upcoming entry day.
- The preview and Run Now results carry a small `trend` summary (gates, entry day, candidate count) for the UI.
- No box runs this yet: the Trend Filter card is still "Coming soon", and the trend filter never applies with CSP-only mode on. The trading rules that use the snapshot come next.

## [5.2.149] — 2026-10-22

### Added
- **A fifth strategy track card: 🚢 Trend Filter (`YRVI-MT`), shown as "Coming soon".** It is the website's YRVI-MT fund: Ride the Wave plus market-trend gates. New puts only when SPY and the stock are at or below their 50-day averages, ranked by highest bid yield; spare cash holds QQQ across weeks while SPY and QQQ are above their 50-day averages and QQQ is above its 200-day; assigned shares are wheeled and never sold; a VIX spike (above 1.75× its 50-day average) drops new puts to ~0.10 delta. The card can't be picked yet. The trading rules land in the next releases, and until then `resolve_track()` never returns YRVI-MT, so no box can show the badge while trading plain Ride-the-Wave rules.
- New setting `trend_filter_enabled` (default off) is the track's identity. YRVI-26 and YRVI-SL now pin it off, which keeps all five tracks mutually exclusive. Existing boxes are unaffected: the default merges in from `settings_default.json`, so their badges don't change.

## [5.2.148] — 2026-10-22

### Fixed
- **The screener's buffer is measured against the option chain's own stock price.** Buffer (how far the 20Δ put strike sits below the stock) is half of the ranking score, and it was measured against `latest_price`, the last close loaded into Render's prices table, while the strike came from the option-chain fetch. When those came from different moments the buffer was overstated after a big move. On 2026-10-22 the monthly rows were fetched midday, and TTMI, down 27% to ~$74, was scored against its $102.15 prior close: a 41% buffer and #1 rank for a put really ~19% below the price. The screen now uses the row's `underlying_price` (quoted with the chain) when Render sends it, and falls back to `latest_price` otherwise. Applies to the entry ranking, the Min Buffer filter and the retention screen. With the live prices, TTMI drops to #17 (19.3%), MTSI #2 → #49 and CRDO #3 → #28.
- Needs the greer_project change that adds `underlying_price` to `/api/targets/csp`. Until that's deployed nothing changes, because every row falls back to `latest_price`.

## [5.2.147] — 2026-10-22

### Fixed
- **Monthly puts (YRVI-CSP-M) found no candidates Wednesday–Friday.** The screen asked Render for weekly put rows and kept the weekly "at least 3 days to expiry" filter, so late in the week every row failed it. On Thu 2026-10-22 an entry-window run got 82 names, kept 0, sold the CSP-only holdings and opened no monthly puts. That filter now applies to weekly puts only. Monthly puts always trade the cycle's monthly expiry.

### Changed
- **Monthly puts rank on the monthly put.** In monthly mode the screener asks Render for `expiry=monthly` (greer_project #38), so each name's premium, delta and buffer describe its next monthly put, not this week's. Rows are kept only if they expire on the cycle's monthly date. If the server answers with anything else (an older deploy that ignores the parameter and returns weekly rows, a 503 before the monthly table is filled, or a 400), the screen falls back to the weekly rows, with a ⚠️ line in the log. The trader re-quotes every name on the monthly chain either way, as before.
- The monthly list differs from the weekly one. On 2026-10-22 it had 215 names against 82, sharing 60. The 40% IV floor and the other server-side filters now apply to each name's monthly row, so some low-volatility large caps drop out and names that list only monthly options come in.

## [5.2.146] — 2026-10-22

### Fixed
- **A timed-out share sale left its market order working at IBKR.** When the wheel check's market sell (CSP-only mode, dropped screener, stop-loss, earnings, no viable CC) didn't fill within 60s, `_sell_stock_market` logged "MANUAL ACTION REQUIRED" and returned without cancelling, so the DAY order stayed live. On 2026-10-22 (dev box) a 400-share HUT sell sat in Submitted past the window and was still working a minute later. It could have filled after the run had written the shares off as unsold, and the run kept treating HUT as held. A timed-out sale now cancels its order and waits up to 15s for the cancel to confirm before reading the fill. If the cancel never confirms, it logs that the order may still be working, with its orderId and permId.
- **Shares sold before the cancel are booked.** All shares filled during the cancel → a normal sale. Some filled → the holding's share count drops, and the proceeds and realized P&L go into `freed_capital` / `shares_sold_pnl` (the `sell_failed` entry gains `shares_sold`, `fill_price`, `proceeds` and `realized_pnl`). The partial sale is posted to Discord like a full one.

## [5.2.145] — 2026-10-20

### Added
- **Run Screener keeps its last result.** Leaving This Week used to throw away the preview, so coming back meant another 1–2 minute run. The api now saves each preview to `/data/last_screener.json` and serves it from `GET /api/screener/last`. The page shows it on open, with a **Last preview** bar giving the time and age (amber once it's over a day old) and a **Refresh** button that reruns it. It's also there after a reload and on another device.
- **A preview still running is picked up.** The request keeps running server-side after you navigate away. When you come back the page shows it as in progress, with elapsed time counted from when it started, and displays the result when it finishes.
- A second preview while one is running gets a 409 instead of starting another dry run on the same IBKR client id. The page follows the running one.
- A saved preview is only returned under the trading mode it was made in, so a paper preview never shows on a live box.

## [5.2.144] — 2026-10-20

### Added
- **The Monday run sells a leftover cash-sweep park before it trades.** The scheduled 9:55 job, Run Now and Run Screener (as a preview) all go through `monday_runner.run_monday`, which now sells an open QQQ/SGOV park bought before today as its first step after the reconcile. Before, only the end-of-week job could sell it, so a failed Friday sell or a re-run later in the week traded with that cash stuck outside the puts. In a cash/IRA account stock has no loan value, so the parked cash could not back a put at all. The proceeds join the CSP budget the same way wheel share-sale proceeds do, and the end-of-run sweep can park the new remainder.
- A park bought **today** is left open. Selling it would be a same-day round trip (a day trade), and a park is only bought once every option slot fills, so a same-day re-run has nothing to put the cash into.
- Normal weeks are unchanged: Friday's job sells the park and those proceeds have settled (T+1) by Monday.

### Fixed
- **A second park sale in one week erased the first's P&L.** `cash_park._record_park_pnl` assigned `park_pnl` instead of adding to it. It now adds. A sale made before this week's `weekly_pnl` row exists (the Monday run selling last week's park) is queued in `pending_park_pnl` and booked by `_write_weekly_pnl`, as `pending_called_away` is, instead of landing in last week's closed row.

### Settlement
- Writing puts against same-day stock-sale proceeds is not restricted by IBKR (the 2026-09-21 HUT put filled against unsettled cash; see 5.2.123/5.2.128), so the puts can use the sale. Buying stock with them is what's restricted, and the end-of-run re-park is already capped by `SettledCash`, so it parks only settled money. A preview adds the sale to idle cash but not to that cap.

## [5.2.139] — 2026-10-03

### Changed
- **The VIX stress rule is now part of the YRVI-CSP-M track.** Picking CSP Monthly turns it on, and its controls (on/off, VIX Level, Stress Delta) moved from their own Settings section to just under the Strategy Track cards. They only appear on monthly CSP-only settings, because the rule does nothing on the weekly tracks. Turning it off on CSP-M makes the box Custom, like changing any other track setting. The level and delta can be tuned without leaving the track.
- The YRVI-CSP-M track description mentions the rule.

### Migration
- A box already on YRVI-CSP-M gets the rule turned on once at api startup, with a bell + Discord notice saying how to turn it off (marker `/data/migration_csp_m_vix_applied`). Boxes on any other track are untouched. Without this they would show Custom after the update.

## [5.2.138] — 2026-10-03

### Added
- **VIX stress rule for monthly puts (YRVI-CSP-M)**, in a new Settings → VIX Stress Rule section. Default **off**. When it's on and the live VIX is above the **VIX Level** (default 20) at the Monday run, new monthly puts target the **Stress Delta** (default 0.10) instead of ~0.20, so strikes sit further below the price. The trader accepts about 0.07–0.12 delta in that case. The 1% Min Bid Yield still applies to every put. The VIX is read once per run from IBKR (delayed `last`; the dev box's paper account returns it), falling back to Yahoo. If neither answers, the run trades the normal delta and logs that. The VIX reading and target delta are logged in `trade_log.txt` (🌡️) and saved on each monthly position.
- Backtest (greer_project `feat/ranking-poc`, `thetadata_vix_pause_test.py`, 2017 – Aug 2026, 5 slots): max drawdown −25.1% → −17.2%, return +12.7% → +12.6% a year, and with 1% a month withdrawn the ending capital went from $99k to $105k. Most of the drawdown benefit is one entry, Mon 2020-02-24 (VIX 17 at Friday's close, ~25 by Monday). That's why the rule reads the live VIX and never uses the prior session's close (IBKR's `close` field). Pausing new puts instead tested worse. On weekly tracks a 0.10-delta put rarely pays 1% a week, so the rule only applies to monthly puts.

## [5.2.137] — 2026-10-02

### Fixed
- **"Gateway · login failed" stayed red after a successful login.** The gateway log monitor counted every `Login attempt: N` line, including IBC's own automatic re-logins after an unanswered IB Key push. After 4 it latched `failed` as a wrong-password loop and stopped reading the log until the container restarted. On 2026-10-02 (live box) four pushes timed out, the status latched at attempt 4 (22:47), and it stayed red after the login completed at 23:16 with the API connected. Re-logins that follow a 2FA timeout or IBKR's "too many failed login attempts, wait 55 seconds" throttle no longer count. The repeated-failure check also no longer stops the monitor, so a later `Login has completed` sets the status back to ok. The throttle line itself was also being counted as an attempt (it contains "login attempts"); the match is now `login attempt:`.

## [5.2.136] — 2026-09-29

### Removed
- **The "Min Position" slider** (`min_position_size`). It saved to `settings.json`, but nothing read it: `position_sizer.py` has no minimum beyond one contract. Found by auditing every key in `settings_default.json` after v5.2.135 turned up three dead Screener Filters sliders. It is removed from Settings, Help, the README, the defaults file and the API model. A value already saved on a box is left in `settings.json` and ignored, as before.

### Docs
- Help and the README describe the v5.2.135 behavior: Max Delta is the screener cap, Trader Max Delta is new, Min Bid Yield applies to every put, the Earnings Window 0 = off, and there are rows for Min OI Notional and the OI order-size rule.

## [5.2.135] — 2026-09-29

### Fixed
- **A put could be written below the 1% minimum premium.** `min_bid_yield_pct` was only checked when the spread was wider than `max_spread_pct`. On 2026-09-28 (live box) no IONQ strike cleared delta, OI and yield, so the scan fell back to $42.50 at a **0.78%** bid yield. Its 19.4% spread was just under the 20% threshold, so nothing checked the yield, and it filled. Now every put must pay the minimum at the bid. If only the mid clears it, one fill-or-kill limit at mid is tried. Otherwise the put is skipped as `low_yield` and the next candidate is tried.
- **The limit-only path no longer falls back to a fill-or-kill at the bid.** That path only runs when the bid pays less than the minimum, so a fill there wrote exactly the put the gate was refusing. This applies to wide spreads too.

### Added
- **"…or OI ≥ N× Order Size"** (`min_oi_order_multiple`, default **5×**, 0 = off) in Settings → Liquidity Filters. A strike now passes the open-interest check if it clears the notional floor **or** has at least N× the contracts being sold open. The $1M notional floor is ~40 contracts at a $250 strike but ~830 at $12. On 2026-09-28 the live box's #1 pick, **SMMT** (12 contracts, 4%+ premium), was skipped with 81 open at $12. The strike scan and the final gate share one rule (`_oi_shortfall`), so they can't disagree.
- The Min Bid Yield % slider's description now says what it does: the minimum premium on every put.
- **"Trader Max Delta"** (`trader_max_delta`, default **0.22**) in Settings → Liquidity Filters. The live IBKR delta at order time is now checked against this instead of a hard-coded 0.21. The screener's Max Delta (0.21) still picks candidates; this allows a notch of Monday-morning drift. On 2026-09-28 SMMT's $12.50 put screened at 0.21 and read **0.211** live, which sent the scan into lower strikes with no open interest.

### Fixed (settings that did nothing)
- **Settings → Screener Filters (Max Delta, Min Buffer %, Earnings Window) were never read.** They were saved to `settings.json`, but `screener.py` always used its constants (0.21 / 5% / 7 days). They now drive the screen: the delta and buffer filters, the client-side earnings check, and the `earnings_days_hide` sent to Render, for both new entries and `get_all_candidates`.

### Notes
- **A box where someone moved one of those three sliders will start using that value after this update.** YRVI live and the dev box both hold the defaults (0.21 / 0.05 / 7), so nothing changes there. Friend boxes can't be checked remotely.
- New settings take their default from `settings_default.json` on every box after the update. No migration is needed. A box that saved `min_oi_notional` keeps its value; the order-size rule is layered on top.
- Monthly puts keep their $250k notional floor. The order multiple applies there too.

## [5.2.134] — 2026-09-28

### Changed
- **On margin accounts, the cash sweep now leaves 2% of net liq unparked** (`MARGIN_SWEEP_CEILING = 0.98`). It used to park everything left after the put collateral, taking collateral + stock + park to exactly 100% of net liq. On 2026-09-28 (dev box) that meant $177,350 of collateral + $14,696 of QQQ against $192,435 net liq. The new puts' first adverse mark move (−$1.7k) then showed the capital-deployed gauge at **101%**. With the headroom the same run parks $11,236 and sits at 98.0% at entry and 98.9% after the move.
- Cash accounts are unchanged; their margin-headroom sizing (v5.2.128) already applies.

### Notes
- The 101% was never real borrowing: the account held ~$182.7k of cash against $177.35k of put collateral. The gauge counts collateral at full strike against net liq, which already subtracts the open puts' current value.

## [5.2.133] — 2026-09-28

### Fixed
- **A dry-run Run Now inflated the week's premium, YTD total and chart.** Dry-run CSP fills were written to `trade_log.json` with no marker, and that file is the durable record the weekly premium, the YTD tracker, the Weekly Premium chart and Discord are all summed from. On 2026-09-28 the CSP-M dry run (7:41 AM PT) followed by the real run reported **$9,113** for the week instead of the real **$5,348**, with GRAB, MRNA, NBIS and an ALAB $305 put that never traded. Dry-run fills are no longer written to `trade_log.json` (`_append_trade_log` drops them). The weekly sum also skips any row flagged `dry_run`.
- **A later real run carried the dry run's fills forward.** `_merge_week_executions` treated `dry_run` as a fill when carrying this week's earlier executions, so the real run kept GRAB/MRNA/NBIS in the week's trades (and GRAB kept a "CSP: Dry Run" card). Only real fills (`filled`, `partial_fill`) are carried now; a dry run's own results still show normally.

### Notes
- This predates the monthly work. It needs a dry-run Run Now and a real run in the same week, which first happened with the CSP-M test.
- The dev box's affected week was corrected by hand (backups in `/data/backup_dryrun_cleanup_20260928/`). Other boxes weren't affected unless they ran a dry-run Run Now and a real run in the same week.

## [5.2.132] — 2026-09-28

### Fixed (from the first CSP-M dry run on the dev box)
- **A monthly put could land on a ~0-delta strike.** GRAB, a $3 stock with $0.50 strike steps, had no strike near 20 delta on the Oct 16 monthly: $3.00 was 0.34 and $2.50 was 0.03. The scan settled on **$1.50 at delta 0.000**, because strikes with no open-interest or bid tick pass the pre-check. Monthly puts now require a real delta of at least `MONTHLY_MIN_DELTA` (0.10) after the scan, otherwise the name is skipped and the next candidate tried. In a live run GRAB would have been skipped anyway (no market data at $1.50), but the dry run reported a fill priced off the $3.00 strike's bid.
- **Monthly names were dropped when the estimated start strike wasn't listed for that expiry.** `reqSecDefOptParams` returns the union of strikes across all expiries. SMMT $9.50 and BE $227.50 were in that list but don't trade on the Oct 16 monthly, so the delta check's qualify failed and both names were skipped. `_monthly_start` now batch-qualifies the nearest few strikes and starts from the first one that actually exists, at or above the estimate (SMMT → $10.00, BE → $230.00).

### Changed
- **Monthly puts use a $250k open-interest notional floor** (`MONTHLY_MIN_OI_NOTIONAL`); weekly keeps `min_oi_notional`, default $1M. A monthly 20-delta strike sits well below the price, where far fewer contracts are open. On the dry run the $1M floor rejected six of eleven monthly names, HUT, TEM, CRDO, IONQ, SMCI ($956k) and ASTS, several with 8–9% spreads. The spread gates are unchanged, and the backtest that justified CSP-M had no OI floor at all. User decision 2026-09-28.

### Notes
- The same dry run confirmed the rest of the monthly path: DOCN, ALAB, MRNA, NBIS (and HUT, TEM, CRDO, IONQ, SMCI, ASTS before the liquidity gate) all re-quoted to Oct 16 strikes at 17–20 delta paying 1.7–2.3% of strike.

## [5.2.131] — 2026-09-24

### Added
- **New strategy track: 🌙 YRVI-CSP-M "CSP Monthly".** It's CSP Only on monthly puts. New ~20-delta puts open the Monday after each monthly expiry (third Friday, or Thursday when that Friday is a holiday) and expire at the NEXT one, ~4–5 weeks later. Assigned shares are still sold the next Monday. Pick it in Settings → Strategy Track; the existing **YRVI-CSP stays the weekly track**, so nothing changes on a box until someone selects it.
- One new setting, `option_tenor` (`"weekly"` default | `"monthly"`), in `tenor.py`. Monthly is honoured only together with `csp_only_mode`, the combination that was backtested. Monthly with the wheel would also need monthly covered calls, so without CSP-only the setting is inert.

### How monthly works
- **Screen:** it's the same Render screener and Best Target ranking, with no Render change needed; everything is query parameters the endpoint already accepts. The weekly premium floor is dropped (`min_target_premium_pct=0`), and so are the local 0.21-delta and 5% buffer filters, because all three describe the weekly put, which is never traded here.
- **Earnings:** a name with a report anywhere from 3 days ago through the monthly expiry is skipped, and an unknown date fails closed. The earnings window becomes `earnings_days_hide` = days to expiry, plus `earnings_recent_hide=3`.
- **Strike:** the screener's strike is the weekly 20-delta. The trader re-quotes each candidate as it reaches it (`trader._monthly_start`). It estimates the monthly 20-delta from ATM IV and days to expiry, snaps up to a strike listed for the monthly expiry, and hands off to `verify_and_adjust_strike`, which settles the exact strike on live delta (0.15–0.21), open interest and the 1% yield bar exactly as for weeklies. Contracts are re-sized to the capital the sizer planned, and the every-put budget check still trims.
- **Entry timing:** new puts open only in the entry window, the entry Monday plus one catch-up Monday (for a missed or partially failed entry). On other Mondays the open monthlies already fill the slots via the existing open-short-put count. An unfilled slot waits for the next cycle rather than opening a put with 1–2 weeks left. Dry runs (Run Screener, the Saturday preview) still size the plan outside the window, so the next entry can be previewed.
- **Discord:** the Saturday plan adds a 🌙 Monthly puts line. It says whether Monday is an entry day and makes clear that the listed strikes and premiums are the weekly screen, not the monthly puts.

### Why
- A 2017–2026 backtest in the private greer_project repo (`docs/THETADATA_RANKING_POC.md`) compared the current screen's names on monthly vs weekly puts. Monthly CSP-only did far better, with no losing year and far fewer assignments. The figures stay there: they're derived from licensed ThetaData data, and this repo is public. The first box to run it is the dev box (the CSP-only arm), starting with the October 19 entry.

### Known limitations
- The Run Screener / Saturday preview shows each candidate's WEEKLY strike and premium; the monthly strike is only chosen at execution. Validate a real monthly selection with the Dry Run setting on and Run Now during market hours.
- Premium arrives once a month, so three weekly posts in four show no new CSP premium.
- The greer_project nightly earnings refresh only covers names paying ≥1%/wk. A few monthly candidates may be refused for a stale date (fail closed), which shrinks the pool but adds no risk.

## [5.2.129] — 2026-09-22

### Fixed
- **The finished-run banner now reports the cash sweep.** On 2026-09-22 a Run Now parked $7,465 in QQQ and the This Week banner said only `Run complete — 0 CSP fill(s), $0 CSP premium`. The sweep is the last step of the Monday sequence and `run_monday` returns its outcome, but `/api/run` never copied it into the run-status payload, so the UI had nothing to show. It now carries a compact `cash_park` summary (status, instrument, the eval's own message) and the banner prints it on a second line — `🅿️ Parked $7,465 in QQQ (10.0 sh @ $746.47)`, or `💤` with the reason when nothing was parked. It matters most on exactly the run that exposed it: an all-wheel week fills no CSPs, so the sweep can be the only thing the run actually did.
- The banner no longer shows two check marks — the message text carried a leading `✅` and the container renders one as well.

### Notes
- The Dashboard card and the Discord alert already reported the park correctly; this was only the This Week banner.

## [5.2.128] — 2026-09-22

### Fixed
- **The cash sweep now sizes against margin headroom, and the QQQ buy stops being rejected.** IBKR refused it on 2026-09-21 AND again on 2026-09-22 with `Error 201 — your Equity with Loan Value [9291.09 USD] must exceed the new total Initial Margin of [9500.00 USD]`. Two facts explain it, both read live from the account: **stock carries no loan value in this IRA** (`EquityWithLoanValue` equals `TotalCashValue` to the cent while $17,507.84 of CRWV counts zero), so buying stock lowers equity without adding any back; and **IBKR prices a market order ~5% above last** for the check, requiring post-trade equity to EXCEED the margin the open puts require. The sweep sized at the full $8,405.15 of available funds, which lands equity at exactly the $9,500 requirement — and below it once the buffer applies. The cap is now `min(BuyingPower, spendable − InitMarginReq) / 1.05`, which puts the order one share under the line instead of one over.

### Changed
- **The v5.2.123 unsettled-cash ledger is removed — that diagnosis was wrong.** It read the first rejection as a T+1 settlement problem and subtracted a ledger of recent sales. On 2026-09-22 the cash was fully settled — `SettledCashByDate` agreed to the cent, gap $0.00 — and the identical order was refused anyway. `settlement.py` keeps only the `SettledCashByDate` parser; `wheel_manager` and `cash_park.sell_park` no longer write a ledger, and `trader.py`'s funds gate drops the annotation built on the same wrong model.
- `rejected_unsettled_funds` → `rejected_margin_headroom`, and its log and Discord text now name the real cause.

### Notes
- **The arithmetic reproduces both rejections to within a dollar**, which is what promoted it from theory to diagnosis:
  - Mon: 11 × $739.01 × 1.05 = $8,535.57 → equity $9,369.58; IBKR said $9,368.63 (off $0.95)
  - Tue: 11 × $745.72 × 1.05 = $8,613.07 → equity $9,292.08; IBKR said $9,291.09 (off $0.99)
  Ten shares would have filled on either day. With this change both size to 10 and clear the requirement by ~$575.
- **`BuyingPower` was the clue all along.** On a cash/IRA account it is exactly `cash − InitMarginReq`, and it falls dollar-for-dollar as stock is bought — the correct ceiling, but an exact one, which is why spending all of it fails. It is now a second cap alongside the explicit arithmetic, lower of the two winning.
- **This settles the persistent-park question: don't.** Stock contributing zero to equity means cash parked in QQQ is collateral the CSPs cannot use, dollar-for-dollar.
- **Kept:** the Error 201 classifier (it fired on both days and handed over the exact figure that cracked this) and the `SettledCashByDate` logging (it is what disproved the settlement theory). v5.2.124's double-subtraction fix is unaffected and still correct.
- Margin accounts are untouched — no buffer, no `InitMarginReq` substitution, still `effective_budget − committed_csp` (the v5.2.58 guard).

## [5.2.127] — 2026-09-21
### Fixed
- **Windows install: the setup script depended on `python3`, which Git Bash does not ship.** `setup_docker.sh` shelled out to it for the secrets-complete check, both live-credential lookups and the dry-run check; `docker/preflight.sh` did the same in three more places. Every one of them silently returned empty, so a Windows installer was told secrets were missing when they were not, and live-mode setup could not confirm its own credentials. All six call sites now use `grep`/`sed`, which exist everywhere this script runs.
- **Windows install: Task Scheduler auto-start registration always failed.** Git Bash's MSYS layer rewrites any bare `/leading-slash` token into a Windows path before exec, mangling `schtasks.exe`'s `/tn`, `/sc` and `/f` flags into `Invalid argument/option - 'C:/Program Files/Git/create'`. Because stderr was discarded, the failure surfaced as "rerun Git Bash as Administrator" — a permissions story for what was never a permissions problem, so following the advice never helped. Fixed with `MSYS_NO_PATHCONV=1` on that one call. The WSL branch is untouched: WSL interop does not do MSYS path conversion.

### Notes
- **Diagnosed and first implemented by @lyleis in PR #120**, during his GEEKOM setup. He got all three root causes right, including proving the Task Scheduler failure was path mangling and not elevation (`whoami /groups`, `net session`). This lands his work rebased onto current main with the two blockers from that review resolved.
- **Blocker 1 — the `|| echo "?"` fallbacks were load-bearing.** `setup_docker.sh` runs `set -euo pipefail`, so removing them meant a failed `curl` propagated and killed the script. Worst at the dry-run check, which runs 5s after `docker compose up -d --build` — exactly when the API often has not finished starting, which is what its own "API still starting" message is for. It would have exited there and skipped Step 5, the Task Scheduler registration this change exists to fix. Verified: as submitted, a dead endpoint exits 7 before reaching the next step; with `|| true`, it prints `?` and carries on.
- **Blocker 2 — `\(true\|false\)` is a GNU extension.** Alternation in a basic regex does not parse under the BSD `sed` on macOS, so the dry-run check would have silently read `?` on every Mac install. Now `sed -E` with `(true|false)`, which is portable.
- Verified on macOS against a mock serving the real JSON shapes, under the same `set -euo pipefail`, with every endpoint up and with every endpoint dead. `bash -n` passes on both files. **The Windows half is unverified here** — no Windows box — but is unchanged from what @lyleis ran end-to-end on his own machine.

## [5.2.126] — 2026-09-21
### Changed
- **The wheel card is now tinted by whether the covered call is written**, the same way the CSP card is tinted by whether the order filled: green when the CC is open, orange when it is only partially covering the shares, yellow while pending, red when the write failed. A holding whose CC *failed* — uncovered shares, real risk — used to look identical at a glance to a fully covered one; that was the whole reason the CSP card had a tint.
- The `failed` CC badge is red rather than grey, matching its card.

### Notes
- **Tint is deliberately not a P&L verdict.** A CC written below the cost basis is the documented default for an underwater holding — keep the shares, take the premium, don't force-sell — so it stays a "below cost" chip beside the ticker and a red Unrealized P&L. Colouring the card red for it would make intended behaviour look like a malfunction, and would make colour mean "execution failed" on a CSP card and "losing money" on the wheel card directly beneath it.
- A status the card does not recognise (a sold row caught mid-refresh) keeps the plain white/grey treatment rather than guessing at a colour.

## [5.2.125] — 2026-09-21
### Added
- **The wheel card now shows what the CSP card shows.** A covered call was reported with six numbers — strike, premium, expiry, unrealized P&L, stop loss, week — while the put that assigned those same shares got contracts, buffer, entry price, actual yield, entry delta, entry IV and fill-vs-quote. The two halves of one trade now read the same way: same 3×3 stat grid, same fill footer, same capital line (`yrvi-app/src/components/WheelCard.jsx`, alongside `PositionCard.jsx`).
  - **Contracts** — covered, shown as `6/8` in orange when the position is only partially covered.
  - **Buffer** — headroom above the stock before the shares are called away, `(CC strike − price) ÷ price`, the same formula the IBKR Holdings table already used for a call.
  - **Price** — the stock price when the CC was written (the header keeps showing the live price).
  - **Act. Yield** — the CC's premium per contract against the cost basis of the shares it covers, which is the capital that call is earning on.
  - **Entry δ / Entry IV** — what the call was written at, not what it is now.
  - **Fill $X.XX (−0.13 vs quote) · via escalation** — the covered call's version of "vs screener": the fill against the mid the call was quoted at when it was picked.
  - A **below cost** chip when the CC strike sits under the cost basis, naming the locked-in loss if it is called away — the default path for an underwater holding, previously invisible on the card.
  - **Week #** moved to the header line beside shares and cost, which is what made room for nine stats in three tidy rows.
- `stock_price_at_entry`, `ref_mid_at_entry` and `order_type` are now recorded for covered calls in `trade_log.json`, which is where all of the above comes from.

### Fixed
- **A coverage top-up no longer erases the CC it is topping up.** `_append_trade_log` is keyed on symbol+expiry+strike+right and a top-up writes at the *same* strike and expiry, so the replace booked only the top-up's own contracts and premium: a 2-contract $184 CC topped up by 1 contract at $55 was recorded as 1 contract, $55. That figure feeds `_logged_cc_premium`, which is what the app prefers over IBKR's commission-baked `avgCost`. Top-ups now accumulate (contracts summed, premium summed, per-contract re-averaged) and keep the original entry snapshot.
- **A covered call's entry buffer was logged with the put formula**, so an out-of-the-money call read as a negative buffer — "ITM at entry" — in the IBKR Holdings table. New records use the call convention; legacy rows are flipped on read (same denominator, so the negation is exact).
- **A losing wheel holding printed its unrealized loss as `$3,118`**, with only the colour carrying the minus. It now reads `−$3,118`.

### Notes
- **None of these numbers are stored on the holding.** They are read from `trade_log.json`, keyed on the CC's own strike and expiry, so when the call expires or the name is re-assigned they go blank rather than showing the dead cycle's figures — the failure mode v5.2.116 (#173) fixed for `cc_status` / `weeks_held`.
- Covered calls already on the books keep their delta, IV, fill and premium (those have been logged for a while); they show "—" for entry price, quote slippage and order type until the next CC is written. An adopted CC that was never logged at all still gets contracts, buffer, price, yield and a fill price backed out of the booked premium.

## [5.2.124] — 2026-09-21
### Fixed
- **On a cash/IRA account the sweep subtracted the open puts' collateral twice, so it parked nothing.** A dry Run Screener on the live Roth reported `remainder=$0.00` against `committed_csp=$9,500.00` while the account held $8,405.15 of genuinely idle cash. For a cash account `monday_runner._compute_effective_budget` sets the budget to IBKR's `BuyingPower`, which is already `ELV − InitMarginReq` — the put collateral is gone from it before `cash_park` sees it — and `cash_park` then subtracted `committed_csp` on top: `8,405 − 9,500 → 0`. The sweep now derives the remainder from **BuyingPower read live at sweep time**, which is what its own docstring has claimed since v5.2.46 and what the code read and discarded. Margin accounts are untouched: there `net_liq − reserved` does not net out collateral, so the explicit subtraction is still what keeps a same-week re-run off margin (v5.2.58).
- The decision line now names which basis produced the remainder, and `cash_park_last_eval` records it as `remainder_basis`.

### Notes
- **The scheduled 09:55 job escaped this by ordering luck, which is why it went unnoticed for 15 versions.** Its budget is snapshotted before the puts are sold, so subtracting the collateral afterwards was correct. Every run where the puts were ALREADY open when the budget was taken — every Run Now, every same-week re-run, every preview after Monday — computed $0 and parked nothing. It only ever under-parks, never over-parks, so it never showed up as a loss, just as a sweep that quietly did nothing.
- **Reading BuyingPower at sweep time removes the ordering dependence entirely.** By then every put the run placed is open and counted exactly once, and it picks up the premium those fills added to cash — $107.21 on 2026-09-21, which the budget snapshot predated.
- Found by the smoke test for v5.2.123: a dry Run Screener with no orders, run purely to confirm the new `SettledCashByDate` logging landed.

## [5.2.123] — 2026-09-21
### Fixed
- **The Monday cash sweep no longer tries to buy stock with money that hasn't settled.** On 2026-09-21 the YRVI live (Roth) box tried to park $8,298 in QQQ and IBKR refused it outright: `Error 201 — Order rejected: your Equity with Loan Value [9368.63 USD] must exceed the new total Initial Margin of [9500.00 USD]`. The cash was genuinely in the account — TotalCashValue read $17,905.15 — but $8,536.52 of it was Friday's proceeds still inside T+1 settlement (IREN 300 shares called away at $44.50, plus the prior week's QQQ park sold for $3,595.68), and a cash/IRA account cannot buy stock with unsettled proceeds. **No account tag says this**: `TotalCashValue`, `SettledCash`, `BuyingPower` and `AvailableFunds` all reported $8,405.15 free at the moment of the rejection, and by the close every one of them read $17,905.15 with the constraint gone. Only the order-entry check knew. The fund now tracks its own recent sales (`settlement.py`) and subtracts anything still inside T+1 from the sweep's cash cap, so the order is never sent.
- **A rejected order and an unfilled order are no longer reported as the same thing.** IBKR refused that QQQ order in 0.2s; the alert said "did not fill — MANUAL CHECK" and named no reason. `cash_park` now reads the rejection out of the trade log: Error 201 on a cash account is reported as an explained skip ("the cash is safe and idle; no action needed") rather than an alarm, any other rejection names the error code, and only a genuine 60s timeout still says "did not fill".
- **The sweep's no-margin cap now takes the lowest of `TotalCashValue`, `SettledCash` and `EquityWithLoanValue`** instead of `TotalCashValue` alone. All three agreed on the day of the incident, but `SettledCash` is the tag that means what the cap is for and ELV is the figure IBKR quotes back when it says no.
- Cancelling the already-dead `cashQty` order no longer logs a misleading `Error 10147: OrderId 6 that needs to be cancelled is not found` next to the real failure.

### Changed
- `trader.py`'s cash-secured funds gate now **logs** unsettled T+1 proceeds under its ceiling, and warns when they exceed it.

### Added
- **The sweep now logs IBKR's own settlement schedule, `SettledCashByDate`, on every run.** It lives in `accountValues()` rather than `accountSummary()`'s tag list, which is why nothing here had ever read it — and it is the only cash figure IBKR publishes with a date attached. On the evening of the incident it read `20260921:17613.1462148;20260922:17905.1462148` while `SettledCash` reported a flat $17,905.15: a $292.00 gap, exactly the CSP + CC premiums written that morning, settling T+1. It is logged beside the decision the run actually made (and persisted to `cash_park_last_eval`), **observation only — it does not move the cap.** Nothing sampled it at 10:01 on 2026-09-21, so the belief that it would have seen the constraint in real time is inference, not evidence. A Monday where it reads low for TODAY while `TotalCashValue` reads high is the proof; the cap can then move onto it, with the estimate in `settlement.py` as the fallback.

### Notes
- **The sweep was blocking its own next cycle.** It sells the park on the week's last trading day, so on a cash account those proceeds are still settling when Monday's buy wants them. 2026-09-14 parked successfully only because nothing had sold the Friday before; 2026-09-21 had both a park sale and a call-away. Every Monday after a Friday call-away — a routine wheel outcome — would have hit this.
- **The CSP gate is deliberately NOT haircut, only annotated.** IBKR applies the unsettled-funds restriction to buying stock, not to writing options: the HUT put sold two minutes before the rejection, against exactly the same cash, filled without complaint, and `Error 201` appears exactly once in the box's entire log history — the QQQ buy. Subtracting unsettled proceeds from the funds gate would have skipped that put and its $108 premium. The exposure is logged so that if IBKR ever does refuse a put on these grounds, the evidence is already there and the subtraction is a one-line change.
- **The haircut is conservative by design.** It counts the full proceeds of a sale as unsettled through the following session, which on 2026-09-21 means $16,945.68 against a true shortfall of $8,536.52. Over-estimating under-parks and costs a few dollars of yield drift; under-estimating earns a rejected order and a manual-check alert.
- **Margin accounts are unaffected** — the haircut applies only when the Cash Account setting is on, read live from settings rather than an import snapshot.
- The preview (Run Screener) still matches a live run exactly: on a preview the run's own freed capital is added to model post-sale cash and subtracted again as unsettled, so the two cancel.

## [5.2.122] — 2026-09-19
### Fixed
- **A stale `discord_feedback_webhook_url` secret no longer overrides the relay and sends feedback to the webhook Discord deleted.** v5.2.121 moved feedback behind the club relay but kept a per-box escape hatch: if a box had that secret set, it posted straight to it and skipped the relay. Before v5.2.4 every box had to paste the club webhook into that secret by hand, so boxes from that era still hold the URL Discord deleted on 2026-09-19 — and the override took priority, so upgrading to v5.2.121 changed nothing for them. The dev box proved it immediately: **Send** returned `404 Client Error: Not Found` against the dead webhook while the working relay sat unused. `api.py` no longer reads that secret at all; feedback always goes through the relay, so upgrading is now sufficient to fix a box.

### Notes
- **The escape hatch was worth less than the trap it set.** It existed so a box could direct feedback to its own channel, and nothing ever used it that way — the secret only ever held the club's own webhook. An override that silently bypasses the fix on an unknown number of boxes is a poor trade for a feature with no users. The relay is now the only path, which is also the point of the relay.
- **The stale secret is ignored, not deleted.** It stays in the secrets store (inert — the webhook behind it is gone) and stays hidden from the Secrets page rather than appearing as a dead row. Nothing has to be cleaned up on any box.
- **The error the operator saw echoed the full webhook URL into the dashboard.** That path is gone with the override; the relay path never interpolates the exception into the message it shows.
- The regression is now covered end-to-end: the test seeds `discord_feedback_webhook_url` with a dead URL and asserts the message still arrives via the relay, and that no webhook URL reaches the UI.

## [5.2.121] — 2026-09-19
### Fixed
- **The Discord feedback webhook no longer ships inside this repo — feedback now goes through a relay on the You Rock Club API.** Since v5.2.4 the Help page's bug/feature form fell back to a webhook URL hardcoded in `api.py` (`_FEEDBACK_WEBHOOK_DEFAULT`), so feedback would work on a fresh box with no setup. This repo is public: a secret scanner found that webhook on 2026-09-19 and Discord deleted it permanently, which broke the **Send** button on every box in the fleet at the same moment — with no remedy except shipping a new version to all of them, including the self-hosted boxes we cannot reach. `api.py` now posts the message to `POST /api/feedback` on the screener API (`greer_project/ledger_sync_api.py`), which holds the webhook in its own environment and forwards to Discord. Nothing in this repo knows a webhook URL any more, and rotating it is one env var on the relay instead of a fleet-wide upgrade.

### Notes
- **No new secret had to be distributed.** The relay authenticates with `render_secret` — already a *required* install-time secret on every box for the screener itself — so nothing changed on David's, Scott's, Johnny's, Lyle's or Pat's boxes beyond the upgrade. A new credential would have meant posting it in `#yrvi_secrets` and talking five people through pasting it, which is exactly the config clutter the baked default was avoiding in the first place.
- **The relay can enforce things a raw webhook cannot.** It rate-limits 5 messages per box per 10 minutes (keyed on `X-Install-Id`, falling back to IP), truncates at 1500 chars so a pasted stack trace can't exceed Discord's 2000-char cap, neutralizes any ``` fence in the message so it can't break out of the code block, and sends `allowed_mentions: {"parse": []}` so an `@everyone` typed into a bug report cannot ping the club. The webhook it replaced would have relayed all of that verbatim.
- **Formatting moved to the server too.** The emoji, label and `v… · mode · timestamp` footer are now assembled by the relay, so how feedback *looks* in the channel can change without shipping a version to every box. The rendered message is byte-identical to what v5.2.120 posted.
- **The POST warms `/health` first.** The relay is on Render's free tier and spins down after ~15 min idle, and feedback is a twice-a-month event, so it essentially always hits a cold instance. Without the warm-up the 30–60s boot ate the request and surfaced to the operator as a failure — the same reason `screener.py` polls `/health` before its real query.
- **Failures now name the fallback instead of leaking a traceback.** An unreachable relay, a missing `render_secret` and a rate-limit all return a sentence the operator can act on ("post it in the You Rock Club Discord instead"), rather than the old `Discord post failed: <exception>`.
- **`discord_feedback_webhook_url` still wins if a box sets it**, posting straight to that box's own channel and skipping the relay. It stays hidden from the Secrets page — it is an escape hatch, not setup.
- **The leaked webhook was deliberately not purged from git history.** Discord already deleted it, so the string is inert, and rewriting the history of a public repo would break `git pull` for every self-hosted box. The scanner alert is resolved by the webhook being dead, not by the commit being gone.

## [5.2.120] — 2026-09-14
### Changed
- **The YRVI-CSP track icon is now 🐢 instead of 🎯.** 🎯 read as "target / precision", which is not what the track is: CSP Only never holds equity through a decline, making it the slow-and-steady arm. 🐢 is a single codepoint with `Emoji_Presentation=Yes`, so like 🏄 and ✋ it needs no U+FE0F and keeps a bold flat silhouette at the ~16px Discord embed footer. Cosmetic only — `resolve_track()` keys off pinned settings, never the glyph, and the unrelated 🎯 in screener/wheel/Discord log lines are untouched.

## [5.2.118] — 2026-09-14
### Added
- **The scheduled Monday run now retries once when a gateway connection failure kills it.** A wedge mid-run is the one failure this fleet sees regularly, and until now it cost the entire week. On 2026-09-14 the gateway's JVM hung at ~8h uptime, the watchdog full-restarted it, and that restart severed the in-flight run's socket inside `wheel_manager`'s CRDO market-sell. The watchdog had the gateway serving again ~60s later — but nothing re-ran the pipeline, so two CCs were written, the share sale never happened, and the CSP half never ran at all: 0 of 5 slots, no `weekly_pnl`, no cash sweep. `run_pipeline` now catches `ConnectionError` / `TimeoutError` (ib_insync's severed-socket and wedged-handshake signatures), waits for the gateway to come back, and re-runs the whole sequence once.

### Notes
- **There is no retry cron to fall back on, which is why this was needed.** Both Monday jobs are `day_of_week="mon,tue"`, which reads like one, but they are guarded by `is_first_trading_day_of_week()` — Tuesday is the *holiday-Monday* fallback. When Monday IS the first trading day and its run dies, Tuesday's firing hits the guard and skips. Nothing re-fires.
- **Safe because it re-runs the whole sequence, reconcile included — not a resume.** Every step is idempotent against live IBKR state: the reconcile re-reads positions, the recovery guard leaves holdings that already carry a short call alone, and `target_fills` subtracts CSPs already open. This is precisely what clicking **Run Now** does, proven end-to-end on 2026-07-06 and again on 2026-09-14.
- **A still-working order is a hard stop, not something to wait out.** The idempotence argument holds for orders that FILLED; it does not hold for one still in flight. A share sale placed moments before the socket died has not moved the position yet, so a retry would size against stale shares and place a second sale. `_gateway_ready_for_retry()` refuses the retry and alerts if `reqAllOpenOrders()` shows anything working.
- **The readiness probe connects for real rather than reusing `_ibkr_reachable()`.** That helper is a bare TCP connect, and the signature failure on these boxes is the port continuing to accept while the JVM is wedged — socat takes the outer connection and cannot forward it, so a client logs "Connected" then times out at the API handshake. Only a real `ib.connect()` proves the gateway is answering.
- Bounds are deliberately tight: **one** retry, ~3 min of patience for the relogin, and no retry started more than 45 min after the run began — the execution time is configured for fill quality, and an hour late is a different trade that a human should choose. Client id **8** is registered in `config.py` for the probe so it can never collide with the wheel check (2) it is about to re-launch.

## [5.2.117] — 2026-09-14
### Fixed
- **Duplicate rows in a `reqPositions()` answer no longer inflate every count derived from it.** Each caller reads the list `reqPositions()` RETURNS rather than `ib.positions()`, because that cache never drops an assigned or expired contract (the 2026-08-22 ghost-position bug). But the returned list is built by appending one entry per `position` callback, where the cache is a dict keyed by conId and therefore self-deduplicating — so nothing guaranteed a contract appeared exactly once. On 2026-09-14 it did not: the Monday recovery run's Step 0 snapshot reported `CRWV 20260918x12, IREN 20260918x20` while IBKR held **-6 and -10** — every option row delivered twice. The recovery guard read 12/6 and 20/10 covered and persisted those counts to `state.json`. A new `capital.dedupe_positions()` collapses rows on `(account, conId)` — a no-op on a clean read, correct however many times a row arrives — and is now applied in `wheel_manager` (both the `detect_assignments` and `run_wheel_check` snapshots), `trader`'s unrecorded-fill recovery, and `api`'s dashboard/Capital-Deployed read.

### Notes
- **The observed failure was in the safe direction, but the bug is not cosmetic.** Over-counting coverage makes the recovery guard leave a holding alone — harmless. The same inflation against a genuinely half-covered holding (6 real contracts of 12 needed) computes 12/12 and skips the top-up, silently leaving shares uncovered; against `open_short_put_capital` it over-reserves and under-deploys the CSP budget; and in `api.py` it double-counts CSP collateral in Capital Deployed, which is precisely the 239%-vs-119% failure that gauge was added to catch.
- **The root cause was not reproducible and is not claimed to be fixed.** Three sequential `reqPositions()` calls on one connection, and two simultaneous clients each calling it, all returned clean rows immediately afterwards. The suspected trigger is a race — the wheel check called it ~350ms after connecting while `detect_assignments`' client had subscribed to the position stream a second earlier — on a box that loses races faster hardware wins. Deduping makes the read idempotent regardless of why a row repeats, which is cheaper and safer than chasing the race.
- Rows without a usable conId are kept, not dropped: an unidentifiable position is not evidence the position is absent.

## [5.2.112] — 2026-09-07
### Fixed
- **A gateway that wedges *during* its own scheduled restart is no longer excused as one.** The auto-restart window suppresses self-heal for `AUTO_RESTART_PATIENCE` (15 min) on the assumption the gateway is cycling normally. But a restart genuinely in progress leaves IBC's command server answering — it returns with the relaunched JVM — whereas a JVM that wedged mid-restart keeps its sockets bound and stops servicing them, so the command server goes silent. The window could not tell those apart, so it spent the full 15 minutes excusing a process that was never coming back, and the soft path it was waiting on cannot work by construction (it runs *inside* the frozen JVM). `_restart_window_excuse_holds()` now probes the command server with the existing side-effect-free `_ibc_command_server_state()`, and a `hung` reply defeats the excuse immediately. Only `hung` does — `unknown` (docker exec itself failed) deliberately keeps waiting, since an unreadable probe is not evidence.

### Notes
- **`AUTO_RESTART_PATIENCE` is deliberately unchanged at 900s.** The paper box's daily morning outage looked like the bound being too short for slow hardware; the logs say otherwise. On 2026-09-03 the soft restart was *accepted* by IBC (`OK RESTART at 07:16 AM`) and still didn't recover it — only the container restart did. On 09-02 the command server was outright `hung`. That is a gateway wedging on its own 07:00 AM scheduled restart, not a slow one, and lowering the bound would have been tuning the wrong number: it would pre-empt legitimately slow restarts elsewhere and force needless 2FA on live, which is the failure mode 5.2.111 just removed.
- The remaining morning downtime on that box is the scheduled restart wedging in the first place — same class as its known daily wedge, and not addressed here.

## [5.2.111] — 2026-09-07
### Fixed
- **The watchdog no longer runs its self-heal ladder against IBKR's nightly server reset.** Every night at 23:45–00:45 ET, IBKR resets its US servers. The gateway stays logged in and its API port stays open, but requests never answer — so `_get_ibkr_data()` blocks past the 45s probe bound and every later poll reports `previous IBKR probe still running`. The watchdog read that as a wedge. On most nights the soft restart appeared to fix it, but only because the window ended on its own; when the restarts landed while IBKR was still resetting, nothing could clear it, **each escalation forced a fresh login, and on live that means an unattended IB Key 2FA push**. On 2026-09-04 four pushes went unanswered on the live box and it sat down for **896 minutes (14.9 hours)** — a scheduled 15-minute outage turned into a 15-hour one. A new `_in_ibkr_reset_window()` now holds off self-heal *and stays silent* inside that window, in both the IBKR-handshake and gateway-port paths, bounded by `IBKR_RESET_PATIENCE` (30 min) so it can never excuse a real fault indefinitely.

### Notes
- **Confirmed IBKR-side, not box-specific.** The live box and the paper box — different Macs, accounts, gateway containers, login sessions and independently-drifting poll grids — fired within the 300s poll grid on **12 of 13 nights (median 39s)**, and on 08-28 *both* ran ~15 minutes late together, 17 seconds apart. Two controls rule out local causes: the boxes sit on **different `auto_restart_time` settings** (11:59 PM vs 07:00 AM) yet share the event to the second, and the paper gateway had restarted 86 minutes earlier that evening, so it is not JVM uptime either.
- Paper never showed the damage because a full restart there re-logs in with no 2FA and recovers in ~5 minutes. Same trigger, same ladder, same code — only live has the 2FA trap at the bottom.
- The window is baked in beside the existing `ET` constant rather than exposed in Settings: it is a fact about the broker, not a fund parameter.
- Silence is deliberate. The event fires nightly on every deployed box, it is not actionable, and paging for it trained the operator to ignore the channel that also carries real gateway faults. It stays observable on stdout, and an outage that outlasts the window pages at full volume with an added line saying it began during the reset.
- Known and **not** addressed here: a box whose local timezone is Eastern puts the default 11:59 PM gateway restart *inside* IBKR's reset window. Such a box is now held silently (the reset check runs first, which is the right outcome), but the scheduling choice is still poor and wants a Settings warning.

## [5.2.110] — 2026-08-29
### Fixed
- **Which file a log line lands in no longer depends on import order.** Every module configured the *root* logger, and `basicConfig()` is a no-op once root has handlers — so whoever imported first won and everyone else's file stayed empty. On YRVIP that meant `risk_log.txt` was **0 bytes since 2026-06-18** despite the risk monitor running ~30 times, `trade_log.txt` held 258 bytes, and `wheel_log.txt` held 523 MB that was almost entirely the *api* container's ib_insync chatter — because a dashboard Run Now lazily imports `wheel_manager`, and that call captured root for the whole process. The documented one-file-per-concern layout has therefore been fiction for months. Modules now use `log_setup.get_logger(name, filename)`, which owns a handler on its own file and cannot be hijacked.
- **`api.py` never configured the root logger at all**, which is what left it open to capture. It now calls `configure_root("api_log.txt")`, so dashboard polling and its IBKR reconnect chatter land in a process log of their own instead of in a *wheel* log.

### Added
- **`api_log.txt`** — the api container's process log, symlinked into `/data` and rotated like the rest.

### Notes
- Module loggers still propagate, so `scheduler_log.txt` remains a complete view of everything that process did and `tail -f scheduler_log.txt` during a Monday run is unchanged. The per-module files are an addition, not a redirection — the only lines that *moved* are the api container's, out of `wheel_log.txt` and into `api_log.txt`.
- Library output (ib_insync, apscheduler, uvicorn) belongs to no YRVI module, so it goes to the process log that `configure_root()` installs. A module run directly (`python wheel_manager.py detect`) configures root console-only: its own lines are still persisted by its own handler, and library chatter goes to the terminal rather than into the module file.
- Module loggers take explicit names (`"wheel"`, `"trader"`, …) rather than `__name__`, which becomes `"__main__"` under a direct run and would otherwise split one module's output across two logger identities.
- Verified against the real modules in both running containers, with `cwd` redirected so the live logs were untouched: in the scheduler each of `wheel`/`trader`/`risk`/`cash_park` resolved to its own file, and in the api container `wheel_manager`'s line reached `wheel_log.txt` while the simulated ib_insync line reached only `api_log.txt`.

## [5.2.109] — 2026-08-29
### Added
- **The `.txt` logs now rotate** — 25 MB per file, 6 backups, so each is bounded at 175 MB instead of growing without limit. `wheel_log.txt` on YRVIP had reached **523 MB / 2.36 M lines** since 2026-06-18, which makes the file a chore to read at exactly the moment you need it. New `log_setup.py` is the single place this is configured; `trader.py`, `scheduler.py`, `risk_manager.py`, `wheel_manager.py` and `cash_park.py` all use it.

### Fixed
- **`cash_park_log.txt` is now persisted.** It was the one log the entrypoint never symlinked into `/data`, so it was written inside the container and destroyed on every `compose up` — the cash-sweep job has effectively had no durable log since it shipped in 5.2.46.

### Notes
- **Rotation had to resolve symlinks to be safe.** In the containers `/app/<log>.txt` is a symlink into `/data`, and `RotatingFileHandler` rolls over with `os.rename(self.baseFilename, …)` — renaming a *symlink* moves the link, not its target. A handler pointed at the symlink path orphans the real log in `/data` at its current size and silently starts writing container-local files that vanish on the next recreate. Verified both ways in a mock `/app` + `/data` layout: `os.path.realpath()` first rotates correctly inside `/data` and leaves the symlink intact; without it, `/data` keeps one frozen file while four rotated files pile up in `/app`. `log_setup.rotating_handler()` resolves the path.
- **`configure()` deliberately keeps `basicConfig`'s first-caller-wins behaviour**, which is load-bearing rather than incidental: the scheduler configures `scheduler_log.txt` at import and only later imports `wheel_manager`, whose own call must not steal the root logger.
- **Sizing follows the observed shape of the growth, which is bursty rather than steady.** 40 of the 72 days in that 523 MB wrote nothing at all; gateway-wedge days (2026-07-17..20, 08-11..17) wrote ~100 k lines each, as IBKR reconnect attempts retried in a loop with every attempt logging ib_insync's full connect → position-dump → disconnect sequence. At 25 MB × 6 a single wedge day costs one backup slot and leaves five for history.
- **Not addressed here: which file a given process logs to is decided by import order.** `api.py` configures no root file handler, so when it lazily imports `wheel_manager` (dashboard Run Now) that module's `configure()` wins and the api container's ib_insync chatter lands in `wheel_log.txt` — which is why a *wheel* log filled with dashboard-poll reconnects. Rotation bounds the symptom; making each process own a named log is a separate change with a behaviour change attached.

## [5.2.108] — 2026-08-29
### Fixed
- **macOS Screen Sharing can no longer strand the entire stack at boot.** The gateway's VNC port was published to the host as `127.0.0.1:${IB_GATEWAY_VNC_PORT:-5900}:5900`, and macOS `screensharingd` binds `*:5900` — an IPv4 wildcard that conflicts with a loopback publish on the same port. Which one gets it is decided by boot order. On 2026-08-29 YRVIP rebooted twice while a Screen Sharing session was connected; Screen Sharing won both races, `compose up` aborted at `ib_gateway` with `bind: address already in use`, and because `api`, `scheduler`, `web` and `view-gateway` all `depends_on` it, every one of them was left in **Created**. Docker Desktop showed a single green container out of six and the box sat dead for 12 hours, missing Saturday assignment detection. The publish is now removed: `x11vnc` still listens on 5900 *inside* the container, `view-gateway` reaches it at `ib_gateway:5900` over the Compose network exactly as before, and nothing binds 5900 on the host.

### Removed
- **`IB_GATEWAY_VNC_PORT` from `.env.compose`** — it only ever selected the host side of a publish that no longer exists. Anyone who wants a raw VNC port for an external client re-publishes it deliberately via the new commented `ib_gateway` snippet in `docker-compose.override.yml.example`.

### Notes
- The docs described this failure in three places (`FAQ.md`, `README.md`, `MAC_MINI_SETUP.md`) and told the operator to work around it by turning Screen Sharing off or moving the port by hand. `MAC_MINI_SETUP.md` went further and asserted the two "coexist fine" because Screen Sharing answers only on the LAN IP and IPv6 — `netstat` on the wedged box showed `*.5900 LISTEN` on both tcp4 and tcp6, so that was never true; coexistence was just Docker usually winning the race. A documented workaround for a collision with a port the application does not use was the wrong trade, and all of that prose is now corrected.
- Removing the publish costs nothing operationally: the built-in View Gateway (`/viewer/`, core since 5.2.69) has been the supported way to see the Gateway screen for 39 releases, and it never went through the host port.

## [5.2.107] — 2026-08-24
### Changed
- **Track icons: YRVI-26 is now 🏄 (was 🌊) and YRVI-SL is ✋ (was 🛑).** The track emoji is stamped into the Discord embed *footer* as well as the Track field, and the footer draws at roughly 16px — where a detailed multi-tone glyph like the water wave turns into an unreadable smudge that reads as a broken-image icon. A custom server emoji is not an alternative: embed footers don't parse `<:name:id>` markup, they print it literally, so the only fix covering both places is a glyph with a bolder, flatter silhouette. `tracks.py` is the single source — the dashboard badge reads it from `/api/tracks`, so nothing else changed.

### Notes
- ✋ is U+270B, a single codepoint with `Emoji_Presentation=Yes`, so it needs no U+FE0F variation selector to render as emoji rather than a text glyph. Worth noting for any future icon pick: neighbours like ✌ (U+270C) and ✍ (U+270D) default to *text* presentation and would need the selector appended.

## [5.2.106] — 2026-08-24
### Fixed
- **A wedged gateway no longer takes the watchdog down with it.** The watchdog reads two fields — `connected` and `error` — but sourced them from `_get_ibkr_data()`, the full dashboard fetch, which takes `_ibkr_lock` and round-trips positions, per-position P&L and account summary. When the gateway wedges that call blocks indefinitely, and since the heartbeat is written only *after* `_watchdog_check()` returns, the watchdog stopped checking in: the supervisor meant to notice a hung gateway hung on the same gateway. The probe now runs in a throwaway daemon thread and is abandoned after 45s (a healthy fetch is ~8s on the slowest box, so this cannot fire on a merely slow one — a false "down" would trigger a spurious gateway restart). A timed-out probe reports not-connected, which is true, and is what the existing escalation already acts on. While an abandoned probe is still in flight no second one starts — it would queue on `_ibkr_lock` and hang too — and its existence is itself evidence the gateway is unresponsive.
- **The watchdog's own self-heal is now execution-window aware** — 20 min normally, 5 min inside the window, polled every 60s there instead of 120s. Outside the window the scheduler's 15-min page should still land first; inside it that ordering is backwards, since paging before acting only tells the operator about a run that is already lost.

### Notes
- This is what made 2026-08-24 unrecoverable on YRVIP. The execution-window cadence (poll 60s, act after 120s) was added after the 2026-07-20 run died the same way, and it never got to run — the thread was not looping at all. Recovery fell through to the 20-minute self-heal, by which point the Monday run had been dead for 22 minutes: three covered calls written but never recorded to state, no CSPs placed, no Discord report.
- A hung fetch still holds `_ibkr_lock`, so dashboard endpoints continue to block behind it. This change stops a wedge from disabling the *watchdog*; making the API itself resilient to a wedged gateway is a separate piece of work.

## [5.2.105] — 2026-08-24
### Added
- **The gateway auto-restart time can be set to any half hour of the day.** The picker offered 16 options, all between 7 PM and 2 AM, encoding an assumption that the restart belongs overnight. That is backwards for the one run of the week that matters: the gateway destabilises as its JVM ages (YRVIP wedges around 8h, live around 10h), so a restart pinned to the small hours guarantees Monday's execution lands on an 8–10 hour old gateway, and the UI offered no way to schedule a fresher one. All 48 half-hour slots are now listed, plus IBKR's 11:59 PM default.
- **A warning when the chosen restart lands inside the execution window** — from the wheel check (exec − 5 min) through an hour past execution, matching the api's own `EXEC_WINDOW_AFTER_MIN`. Opening the whole day introduces one genuinely damaging choice the old list made impossible: restarting *while orders are being placed*. The check handles the midnight wrap, so it still works for an execution time in the small hours.

### Fixed
- **Closed positions no longer appear in the Holdings table.** IBKR reports a position closed during the session as an explicit `position == 0` row and keeps returning it in every later `reqPositions` snapshot. Those were rendering as holdings, and because `reqPnLSingle` still returns a residual value for the conId, a sold-out name showed as 0 shares sitting next to a full market value — on 2026-08-24 the CSP-only box's five liquidated stocks all came back that way, AAOI as 0 shares worth $77,742, with Holdings reading 11 rows against an actual 6. This is the mirror image of the ghost-option bug fixed in 5.2.101: there ib_insync's cache never *sent* the zero so assigned puts lingered; here IBKR does send it and we were faithfully rendering it. Reading the `reqPositions` return was necessary but not sufficient — the snapshot has to be filtered too.

### Notes
- The backend already accepted any restart time; `POST /api/gateway/patch-restart-time` never validated against the 7 PM–2 AM range. This lifts a UI limitation rather than adding a capability.
- Applying a restart-time change still restarts the gateway *container*, which takes the fresh-login path and raises an IB Key 2FA push on live. The nightly auto-restart itself does not: verified in the live gateway log, where 11:59 PM restarts show `Restart in progress` → `Login has completed` in 5 seconds with no Second Factor dialog, while container restarts show `Second Factor Authentication initiated` every time.

## [5.2.103] — 2026-08-24
### Fixed
- **Strike selection now weighs open interest and yield, not delta alone.** The chain scan picked the adjusted strike purely on delta; open interest and yield were only consulted afterwards by `check_liquidity`, which can reject a strike but cannot send the scan back for a better one — so the selector committed blind and the verifier could only veto. Open interest pools on round strikes and the off-round strikes between them run 6–170 contracts, so delta-only selection walked straight into them: on 2026-08-24 MRNA took $124 (OI 42, $520,800 notional) and was skipped, with $120 four dollars below at OI 3,698 ($44.4M) still paying 1.04%. `_scan_strikes` now works in two tiers — first a strike inside the delta cap that also clears the OI floor *and* pays the 1% bid yield, otherwise the first strike inside the delta cap, byte-for-byte the old behaviour.

### Notes
- The 1% test in tier 1 is load-bearing rather than decoration. The scan walks *downward*, so every step buys a lower delta with a smaller premium; an OI-only preference trades yield away to find a liquid strike, and an earlier revision of this change would have written IONQ at 0.66%. Tier 2 is deliberately a plain delta match and not a relaxed tier 1: anything cleverer changes the pick when tier 1 finds nothing, so falling back to precisely the old choice means this can only turn a skip into a fill, never a good fill into a worse one.
- Open interest and the bid ride along on tick list 101 in the greeks request the scan already makes — both populate at ~1s while delta is the slowest tick — so this costs no extra round trips. Unknown OI or bid is treated as pass and left to `check_liquidity`.
- This fixes strike *selection* only. CRDO and IONQ were correctly skipped on 8/24: neither had any strike inside the delta cap paying 1% (CRDO topped out at 0.99%, IONQ at 0.88%), so no selection rule would have saved them. The screener itself still has no liquidity awareness — it ranked MRNA #1 on a strike with 58 open contracts.

## [5.2.102] — 2026-08-22
### Added
- **Strategy Tracks — pick a tested wheel configuration by name, and see which one the box is running.** The three You Rock boxes each run a different arm of the strategy comparison on purpose (CSP-only, ride-the-wave, stop-loss), but that choice lived as three loose toggles with nothing naming the combination or showing it at a glance. Settings → Fund Settings now leads with a **Strategy Track** picker — **🌊 YRVI-26** (Ride the Wave), **🛑 YRVI-SL** (Stop Loss, 10%), **🎯 YRVI-CSP** (CSP Only) — and the active track appears on the Dashboard and in the footer of every Discord post.
- **The track is DERIVED from the live settings, never stored.** There is no `track` field on disk: a track *is* the settings it pins, so selecting one simply stages those toggles (they visibly move) and Save writes them like any other edit. `resolve_track()` in the new `tracks.py` is a pure function of settings.json, recomputed on every read — so changing any pinned setting by hand drops the badge to **🔧 YRVI-Custom** on its own, with no migration, no sync step, and no way for the label to drift from the box it describes. A stored label would be a cache, and this release also fixes what an unvalidated cache does (see 5.2.101).
- **"Don't care" pins are load-bearing.** YRVI-CSP pins only `csp_only_mode`, deliberately *not* the stop loss: `csp_only_mode` short-circuits at Step 0b of `run_wheel_check` and skips every remaining step, so `wheel_stop_loss_enabled` is unreachable rather than wrong. Pinning it would have made a genuine CSP-only box read "Custom" purely because a dead toggle was left on. Conversely the 10% stop **is** part of YRVI-SL's identity — a 15% stop was tested and rejected — so a box at any other percentage reads Custom, because its numbers genuinely aren't comparable to the tracked fund.
- A missing pinned key never matches, so a failed settings read degrades to Custom instead of confidently reporting Ride the Wave. Track definitions are served from `GET /api/tracks` rather than duplicated in the frontend — the Settings page re-runs the match against unsaved edits to preview a selection, while `GET /api/status` carries the authoritative answer recomputed from disk.
- **Discord posts are stamped with the track**, resolved at post time via `config.get_settings()` (which re-reads settings.json on every call) rather than baked into the module-level footer constant — a snapshot would go stale the moment someone switched tracks, the same trap the DRY_RUN import snapshot fell into. Discord is the permanent audit trail, so the footer now answers "which arm produced these numbers?", which matters most on the standalone boxes where Discord is the only channel. The weekly results card also promotes its zero-width grid spacer into a real **Track** field.

### Notes
- The Dashboard hero card hosts the badge rather than the status bar: that header is already full at 1280px — the account number overflows it before anything is added — and a pill there pushed the LIVE/PAPER badge off screen, which `StatusBar.jsx` calls out as the one thing that must never happen.

## [5.2.101] — 2026-08-22
### Fixed
- **Assigned and expired options no longer linger in IBKR Holdings, inflating Capital Deployed.** On 2026-08-22 all five Aug-21 CSPs had been assigned Friday — the stock was in the account at exactly strike − premium — yet the dashboard still listed all five as open short puts *alongside* the new stock rows, double-counting $240,250 of phantom CSP collateral and reporting Capital Deployed at **239%** of net liq instead of the true 118.7%. The broker was right the whole time: a throwaway client connected to the same gateway in the same minute saw only the five stock positions. The bug was ours. `_fetch_ibkr_data` called `ib.reqPositions()` and then read `ib.positions()` — but `ib.positions()` does not return that request's snapshot, it returns ib_insync's *accumulating* `wrapper.positions` dict, which only ever removes a contract when IBKR sends an explicit `posSize == 0`. An option that is assigned or expires never gets that zero update; it simply stops appearing in subsequent snapshots. So the dead contract stayed in the dict for the life of the connection — and since v5.2.96 the api holds **one long-lived shared connection**, that meant indefinitely, surviving every 30s poll. Now reads the list `reqPositions()` returns, which is exactly what IBKR sent for that request. Verified stable across repeated polls (no re-subscription leak, no hang).
- The tell-tale, for next time: a ghost option row shows `—` for Market Value, Price, and Unrealized P&L, because the contract no longer exists to quote — while stock rows in the same table price normally. To confirm in seconds, connect a throwaway clientId and compare its `reqPositions()` count against the api's `[api] reqPositions returned N items` log line. Note that `docker logs` retains lines from *before* a restart, which can make a successful fix look like it changed nothing.

## [5.2.99] — 2026-08-17
### Added
- **The IBKR Holdings table now shows the underlying stock price on every option row, with the live distance to the strike.** The row already answered "what is this option worth" but never "where is the stock" — the one number that decides whether a put is a problem — so checking `AAOI 145P` meant leaving the dashboard for another app. Each option row now carries a second line under the instrument name (`AAOI $154.89 · 6.4% OTM`), colored green ≥5% out of the money, amber inside 5%, red once it is in the money. Vertical space, not a new column, so the table keeps its width.
- API side: `_underlying_prices()` quotes each held symbol on the existing shared IBKR connection inside the same 30s-cached snapshot, and `portfolio[].underlyingPrice` flows through `/api/positions` untouched. Qualified stock contracts are cached process-wide (a conId never changes), symbols already held as stock reuse that row's own price rather than opening a second subscription, and every subscription is cancelled. Streaming nan falls back to the last daily close (`timeout=10`, so a sulking historical farm can't hold the snapshot hostage) and then to the previous snapshot's value, so a silent tick holds the last good price instead of blanking the row.

## [5.2.93] — 2026-08-05
### Fixed
- **The gateway no longer parks on an unrecoverable "recover settings?" dialog after a TWS version bump — the failure that took yrvip down and had it nagging on every start.** IB Gateway's settings (`ibg.xml`, an encrypted `IBGZENC` blob, plus its `ibg.<Day>.xml` daily backups) are written in a version-specific format. The image is `FROM …ib-gateway:latest` and the build runs `--pull`, so an upgrade adopts the newest upstream TWS — and a new **minor** version (10.48 → 10.49) **cannot load the settings the old minor wrote**. Rather than fail quietly, the gateway shows a modal IBC has no handler for — *"We are having trouble loading your settings … recover them from the backup below?"* — which nags on every start when the rest is fine and **hangs the gateway entirely** when the on-disk settings are also stale (yrvip sat wedged ~27h on 2026-08-04 this way). Root-caused on 2026-08-05: moving the old-format settings aside let 10.49 start fresh and connect with no dialog (a gateway with *no* settings generates defaults silently — the dialog only fires on a *present-but-unloadable* file). New entrypoint self-heal `self_heal_settings_on_version_change` records the last-run TWS **major.minor** and, on a change, archives `ibg.xml` + its `.xml` backups (preserved, never deleted) **before** the gateway launches, so it regenerates clean settings. The API config it needs is reapplied from `jts.ini` every start, so only UI prefs reset. Compared at major.minor so routine patch updates (10.49.1c → 10.49.1d) never reset settings.
- **The cold-restart no longer deletes IB Gateway's encrypted token blob.** `_clear_gateway_autorestart_state` (the token-expiry cold-restart self-heal, v5.2.90) cleared `[Logon] Restart=OK` **and** `find … -name ibg.tmp -delete`d the encrypted session-token file. `Restart=OK` is the only restore trigger — with it gone the gateway never consults the token — so deleting the blob was unnecessary, and deleting IB Gateway's own encrypted state files is exactly the kind of thing that risks a later "trouble loading settings" corruption. It now clears the flag only.

### Added
- **A watchdog self-heal monitor** — a second api daemon thread that restarts the api process (`os._exit(1)` under `restart: unless-stopped`) if the watchdog heartbeat goes stale ≥20 min. On 2026-08-04 the watchdog thread went silent for 15+ hours with no logged exception — either it died on a `BaseException` outside `except Exception` or hung in a blocking call, and nothing inside the same dead thread could recover it. The scheduler's dead-man's switch detects the silence but only *advises* a reboot; this actually acts — a fresh process gets fresh threads. (Also hardens `_run_watchdog`'s cadence read against an exception mid-loop.)

## [5.2.90] — 2026-07-28
### Fixed
- **The watchdog can now self-heal the routine weekly token-expiry wedge — the failure that left yrvip down for over two hours on 2026-07-28.** After IBKR's weekly token reset (Sunday 01:00 ET), IB Gateway's saved auto-restart session token is dead. On a plain `docker restart`, the Gateway sees `[Logon] Restart=OK` in `jts.ini` plus the encrypted token blob (`<userdir>/ibg.tmp`) and enters *"auto-restart mode: restoring session token"* — restoring the **expired** token, which the server rejects (*"The security tokens associated with your login credentials have expired… please manually enter your username and password"*), parking the Gateway on the login dialog indefinitely (the JVM stays up, logging `instance of control is not created yet`). **Every subsequent plain restart restores the same dead token and re-parks** — so the watchdog's soft→full escalation gave up with "manual intervention needed" and the box sat wedged. Root-caused on yrvip by reading `launcher.log`: the restart logged `AutoRestartDescriptor[autoRestartType=DAILY, sessionToken=…]` then `Authorization failed: … security tokens … have expired`.
- **New cold-restart escalation.** When a full restart doesn't recover the gateway within its grace window, the watchdog now escalates to a **cold restart** (`_cold_restart_ibgateway`): it clears the saved auto-restart state inside the container (`sed` out `[Logon] Restart=OK`, delete `ibg.tmp`), then restarts — forcing a fresh credentialed login that gets a new valid token. The full escalation ladder is now **soft → full → cold → page**, wired into both the gateway-port-down and the API-handshake-dead branches. The cold restart fires **only after a normal full restart has already failed**, so a routine wedge (whose token is still valid) is never needlessly forced into a fresh login — on LIVE that means the necessary IB Key 2FA push arrives only when the token genuinely expired, not on every self-heal. Recovery/heal messaging and state resets updated for the new tier. Proven by recovering yrvip with exactly this clear-then-restart sequence.

## [5.2.89] — 2026-07-21
### Changed
- **Stop Loss on Wheel Holdings now defaults ON (10% below assigned strike).** After testing YRVI-SL (stop-loss on) against YRVI-26 (exit only on call-away or a screener drop), the You Rock team agreed the stop loss is the more conservative posture and should be the baseline. `wheel_stop_loss_enabled` flips from `false` to `true` in `settings_default.json` and in every code/UI fallback (`config.py`, `wheel_manager.py`, `Settings.jsx`), so a **fresh install** gets it on out of the box. The percentage default is unchanged (10%). This is still the weekly Monday check — 5 min before execution — not an intraday stop.
- **Existing boxes are migrated once, then notified.** Every already-installed box has an explicit `wheel_stop_loss_enabled: false` in its settings.json (the entrypoint materializes the full default file at install time), which the new default can't override on its own. A one-time, marker-gated migration (`_apply_stop_loss_default_migration`, run on api startup) flips that explicit `false` to `true` exactly once and posts a Discord + in-app notice explaining the change and how to turn it back off. It only touches an explicit `false` — a box that already has it on, or wants the old behavior after seeing the notice, is respected: the migration runs once and never overrides a later choice. The sell only ever happens at the weekly Monday check, so an operator who prefers YRVI-26 behavior has until Monday to opt out.
## [5.2.88] — 2026-07-21
### Fixed
- **The gateway self-heal can now recover a wedge that `docker restart` couldn't — the exact failure on Johnny's box on 2026-07-21.** The Restart Gateway button and the watchdog both recovered a wedged gateway with `docker restart ib_gateway` — an *in-place* restart of the existing container. When the container is wedged mid-stop, that restart hangs and times out, and the button shows **"Restart failed"** with nothing else to try. On 2026-07-21 the box sat down after a healthy Monday run; the button failed, but relaunching from the Startup **dock icon** — which runs `docker compose up -d` — brought it straight back. The difference is restart-in-place vs. **recreate**: compose tears the stuck container down and stands up a fresh one from the same image and the persistent volumes (no data loss). `_full_restart_ibgateway()` now escalates automatically — if `docker restart` fails, it runs `docker compose up -d --force-recreate --no-build ib_gateway` before giving up. Every caller (the button, `/api/gateway/unwedge`, and all watchdog branches) gets the escalation for free, so the watchdog can now self-heal the class of wedge it previously could only page about.

### Added
- **A dead-man's switch so a silent watchdog can no longer go unnoticed.** The 2026-07-21 outage was invisible until the operator happened to look: the gateway was wedged for hours and the api-side watchdog produced no alert — not even in the local bell. On a Discord-only box, a watchdog that stops paging is a blind spot. The **scheduler container** (a separate process that stays up when the api watchdog jams) now watches a heartbeat the watchdog writes after each completed check cycle (`/data/watchdog_heartbeat.json`). If it goes stale for **15 minutes** (≈3 missed cycles), the scheduler pages Discord — *"gateway watchdog silent — monitoring and self-healing are DOWN; relaunch from the dock icon or reboot"* — and sends a ✅ when it resumes. Discord is deliberate: the in-app bell is served by the api, which may be the thing that's down. Suppressed during the scheduler's own cold-start grace (which also covers upgrades and Restart All, both of which bounce the scheduler) and while trading is intentionally paused.

## [5.2.83] — 2026-07-20
### Fixed
- **A fresh install no longer produces a launcher that is broken on its first click.** `yrvi_startup.command` was deleted in **v5.2.29** when the launcher went headless, but `setup_ibc.sh` kept building the Desktop app from `assets/app_template/`, whose executable still ran `osascript … tell application "Terminal" … do script "bash '$PROJ/yrvi_startup.command'"`. Every box set up with `setup_ibc.sh` since then got an app that pops a Terminal and prints `No such file or directory` — and **can never self-heal**, because the repair (`sync_launcher_icon` in `scripts/yrvi-launch.sh`) lives behind the very launcher that fails: the stale bundle calls the deleted `.command`, never `yrvi-launch.sh`. Caught on David's box on 2026-07-20, roughly 15 versions after the file disappeared. `setup_ibc.sh` now delegates to `scripts/install-startup-app.sh` — the same installer `setup_docker.sh` and the login-time launcher already use — and `assets/app_template/` is deleted. Two install paths that disagreed are now one.
- The legacy Desktop artifacts (`~/Desktop/YRVI Startup.app`, `~/Desktop/YRVI Startup.command`) are removed during setup, so nobody double-clicks the dead one; the installed app lives in `/Applications`.
- **Setup can no longer regenerate the app icon from `assets/yrvi_logo.png`.** That block rebuilt `assets/YRVI.icns` whenever the logo was newer — and `yrvi_logo.png` is the corrupted screenshot with the transparency checkerboard baked in that v5.2.63 fixed. It was one `touch` away from silently undoing that fix and committing a bad icon back into the repo. The committed `.icns` is now the only source.

### Note
- The manual step is delivered automatically: `UPGRADE_NOTES["5.2.83"]` in `api.py` fires once through `_send_discord_alert` for any box upgrading across this version, so it lands in the dashboard bell **and** Discord. A box that never upgrades still needs telling by hand.
- **This fixes new installs only.** An upgrade cannot repair an already-installed bundle — it runs inside the api container, which has no `/Applications` and no AppKit. Any box set up with `setup_ibc.sh` since v5.2.29 needs `bash scripts/install-startup-app.sh` run once by hand, then the Dock item dragged out and back (the Dock will not reload a tile in place).

## [5.2.82] — 2026-07-20
### Fixed
- **The Monday run no longer gives up 15 minutes before its own gateway repairs itself.** On 2026-07-20 the paper box wedged at 09:50 (port OPEN, API handshake dead — a reconnect wedge). The 09:55 run tried three times over **32 seconds**, aborted the whole pipeline, and the api watchdog cleared the wedge at **10:10**. No covered calls were written, no stop losses evaluated, and no CSPs placed — with **three hours of market left** and a fix that arrived on its own. The run tolerated 32 seconds of a fault whose automatic repair needs 10-15 minutes minimum (`WATCHDOG_INTERVAL` 300s + `ALERT_THRESHOLD` 600s): it gave up roughly **20× faster than the system could heal**. The Monday path (`wheel_manager._connect`, `trader.connect`) now retries for up to **30 minutes**, and on the second failed connect posts to the new `POST /api/gateway/unwedge` rather than waiting out the full watchdog latency. Today's wedge would have connected at 10:10 and traded normally.
- **The watchdog now watches closely when it matters.** A five-minute poll with a ten-minute threshold cannot protect a job that starts at a known time. Inside the execution window (`execution_time` −20 min to +60 min, on the week's actual trading day) it polls every **60s** and acts after **120s** — about 80 minutes a week of tighter cadence, so a wedge appearing just before the run is cleared *while the run is still retrying* instead of a quarter-hour after it died.

- **A soft restart is no longer attempted when it cannot possibly work.** IBC's command server runs **inside the gateway's JVM** — the same JVM as the API listener. When that process wedges it keeps its sockets bound but stops servicing them, so the command server goes silent along with the API, and a soft restart is impossible by construction: the thing asked to perform it is inside the frozen process. That is what happened on 2026-07-20 — the soft restart returned an *empty* reply and the log recorded only `accepted=False`, which read as a broken soft path when the real cause was a hung JVM no soft restart could ever fix. `_soft_restart_ibgateway()` now probes first with a deliberately invalid command (`YRVIPROBE`), which IBC answers `ERROR Command invalid` when healthy — proving the server is listening **and servicing requests** without asking it to do anything. Verified on a healthy gateway: the probe answers in milliseconds. A silent or timed-out probe means the JVM is wedged, so we skip straight to the full restart instead of burning ~20s on a `docker exec` that was never going to return.
- **`_soft_restart_ibgateway()` returns `(accepted, reason)` instead of a bare bool** — `accepted` / `hung` / `absent` / `rejected` / `unknown`. Collapsing every failure into `False` is what made 2026-07-20 take an afternoon of log archaeology to explain. Discord alerts and the unwedge response now say *which* one, so "the gateway JVM is wedged, so only a full restart can clear it" reaches you instead of a mysterious refusal. On live that also means a 2FA push arrives with a reason attached.

### Changed
- `POST /api/gateway/unwedge` — soft restart first (reuses the session: **no login, no 2FA**), full restart only if IBC's command server refuses or is unreachable. Deliberately separate from `/api/gateway/restart`, which is the operator's one-click button and goes straight to a full restart. Both share the existing cross-episode cooldown, so a retrying run and the watchdog cannot stack restarts into an IBKR lockout.
- One retry policy, `config.connect_with_retry`, replaces four near-identical copies. The read-only callers (`risk_manager`, `cash_park`) keep the fail-fast 3-attempt behavior on purpose — they place no orders, so alerting beats blocking. A **CLOSED** port fails fast on every path: nothing listening is a container-down fault the watchdog's restart path owns, not something to wait out.
- New setting `ibkr_connect_deadline_sec` (default `1800`). Retries are additionally clamped to stop at **15:00 ET**, an hour before the close, so a late recovery fails cleanly instead of rushing a week's orders into the closing hour.

## [5.2.69] — 2026-07-16
### Changed
- **View Gateway is now part of the core stack instead of an opt-in extra — and the upgrade finally rebuilds it.** `scripts/yrvi-build.sh` rebuilt `secrets`, `ib_gateway`, `scheduler`, `web` and `api`; `view-gateway` was **not in that list at all**, because it sat behind a compose profile (`viewer`) that a plain `compose build` skips. So since the viewer shipped in v5.2.41, **every source change to it silently failed to deploy** while the dashboard reported the upgrade succeeded. Nobody noticed, because nothing in it had ever changed — until v5.2.68 moved the viewer onto the dashboard's `/viewer/` origin, at which point the upgrade half-landed (`web` got the new proxy, `view-gateway` kept the old page) and **broke a viewer that had been working**. Caught on the paper box by an operator noticing the viewer container hadn't restarted. The profile is gone: the viewer is an ordinary service, built and restarted alongside `scheduler` and `web`, with the same per-service `timeout` guard and `failed_services` reporting. A service that is special-cased out of the build list is a service that drifts.
- **Nothing to start any more.** The viewer runs with the stack, so **Help → System Diagnostics → View Gateway** is now a plain link to `/viewer/`. `POST /api/view-gateway/start` is removed (43 endpoints, down from 44), along with its button state machine and one more use of the Docker socket. It also removes a real failure mode: that endpoint carried a 180s timeout and the message *"the first build can be slow"* — the old design could stall your first click on a 539MB image build at the exact moment something was wrong. A troubleshooting tool should already be running when you need it.
- The cost of always-on is ~**22MB of RAM and ~0.01% CPU** — against the ~1GB used by the IB Gateway it watches. Reachability is unchanged: the viewer's own port stays bound to `127.0.0.1:6080`, and it is served at `/viewer/` on the dashboard's origin, so it reaches exactly as far as the dashboard does and no further.

### Fixed
- **`docs/view-gateway.md` claimed the viewer "never reads the `vnc_server_password` secret".** It does, and has since the password auto-fill was added — the container fetches it at startup and writes it into a same-origin `vnc-config.js`. The doc has been corrected. That file is served wherever the dashboard is, which is **no wider than the dashboard's own `GET /api/secrets/vnc_server_password`** — so it is not extra exposure, but the doc should not have been describing a property the code stopped having. (Third stale security claim found this week, after the `:8001` bind in v5.2.61 and the entrypoint comment in v5.2.68.)

## [5.2.68] — 2026-07-16
### Fixed
- **View Gateway now works from a phone — it is served on the dashboard's own origin instead of its own port.** The viewer container binds `127.0.0.1:6080`, so it is reachable only *from the box*. The dashboard built its URL as `<hostname>:6080`, which resolved fine when you were sitting at the machine but was unreachable from anywhere else: over a private overlay, `tailscale serve` publishes only the dashboard's `:3000`, so the viewer tab opened to nothing and died. nginx now proxies the viewer at **`/viewer/`** on the dashboard's origin (websocket upgrade + a 1h idle timeout, since a viewer sits idle by design while you watch for a dialog), and the dashboard opens `${origin}/viewer/`. The viewer now follows the dashboard wherever it is already reachable — phone included — with **no new port published, nothing new exposed, and no per-box configuration**. The viewer's own `:6080` stays loopback-bound and keeps working directly, unchanged.
- **The viewer's websocket resolves relative to its page.** `view.html` hardcoded an absolute `/websockify`; behind the `/viewer/` proxy that hit the dashboard's SPA fallback, which cheerfully answered **200 with `index.html`** — so the socket dropped with close code 1006 and the page reported the misleading *"IB Gateway VNC not reachable. Is the gateway running?"* while the gateway was perfectly healthy. It now derives the path from `location.pathname`, so it is `/websockify` served directly and `/viewer/websockify` behind the proxy. Verified both ways: the Gateway screen paints on `:6080/view.html` **and** on `:3000/viewer/view.html`.
- **The viewer now has a "← Dashboard" link, because on a phone it is the only way out.** Making the viewer same-origin had a side effect: iOS keeps same-origin navigation *inside* the installed web app, which has no browser chrome and therefore no back button — so opening the viewer stranded you until you force-quit the app. (Previously `:6080` was a different origin, so iOS bounced it to Safari and the app switcher was your escape hatch.) Both viewer pages now show a 44px back link — Apple's minimum touch target, offset for the notch — that appears **only when served under `/viewer/`**, where the dashboard is genuinely on the same origin. Served straight off `:6080` it stays hidden, because there the dashboard is on another port and the link would be a dead end (and you have browser chrome anyway). On desktop nothing changes: the viewer still opens in its own tab.

- **Corrected a stale security comment.** `docker/view-gateway/entrypoint.sh` claimed the auto-filled VNC password is *"served only on loopback"*. That is no longer true (`/viewer/vnc-config.js` follows the dashboard), but it is **not a new exposure**: the dashboard already serves that identical value on the same origin via `GET /api/secrets/vnc_server_password`. The boundary for both is, and remains, the network — every published port stays bound to `127.0.0.1`, and the dashboard must never face the internet. See `docs/dashboard-auth.md`.

## [5.2.67] — 2026-07-15
### Fixed
- **The launcher icon now installs itself — no Terminal, no dragging the Dock icon out and back.** An upgrade **cannot** install it: it only `git pull`s, and the build runs *inside the api container*, which mounts just `/host_repo` and has no `/Applications` and no AppKit. So `assets/YRVI.icns` was updated while the installed app kept its old icon indefinitely. `scripts/yrvi-launch.sh` runs on the **host** at every launch and — the key detail — the app bundle invokes it as `$PROJ/scripts/yrvi-launch.sh`, i.e. **the repo's copy**, so an upgrade updates this logic too. It now compares the repo's `.icns` against the installed bundle's and re-runs `install-startup-app.sh` only when they actually differ (the normal path is one `cmp`). It runs **last**, after the API is confirmed up, so a cosmetic step can never delay or fail the trading stack, and it swallows its own errors.
- **The Dock's stale icon is now cleared properly, and the long-standing "you must remove it from the Dock and drag it back" is no longer true.** Established by controlled experiment: the staleness is the Dock's **own persistent icon cache** at `$(getconf DARWIN_USER_CACHE_DIR)com.apple.dock.iconcache` (~7.4MB, **user-owned — no sudo**, and macOS rebuilds it automatically). Deleting it plus `killall Dock` refreshes the tile **in place**. Two plausible theories were tested and **both failed**: `killall Dock` alone does nothing (matching earlier findings), and `lsregister -f` + `killall Dock` does nothing either — so LaunchServices re-registration is not the lever. `NSWorkspace.icon(forFile:)` updates *instantly* on `setIcon`, proving IconServices is never stale; the custom-icon resource fork (which overrides `CFBundleIconFile`) and the never-bumped `CFBundleVersion` (`1.0`, since Info.plist is only written when missing) are real oddities but are **not** the cause. Because clearing the cache re-renders every app's icon once, it is gated strictly on an actual icon change. Verified end-to-end on the dev Mac: old icon installed → hook run → bundle matches repo, `NSWorkspace` resolves the new icon (corner alpha 255 → 0), the Dock tile visibly changed with no re-drag, and a second run correctly did nothing.

### Removed
- **The v5.2.63 launcher-icon upgrade note.** v5.2.66 added it to tell operators to run `install-startup-app.sh` by hand; the launcher now does it for them, and an alert instructing someone to run a script that already ran is worse than saying nothing. `UPGRADE_NOTES` is intentionally kept (now empty) for a future step that genuinely cannot be automated.

## [5.2.66] — 2026-07-15
### Added
- **An upgrade that needs a manual step now tells you so, instead of hoping you read the changelog.** v5.2.63 shipped a fixed launcher icon, but an upgrade **cannot install it for you**: the icon lives in the already-installed `/Applications/YRVI Startup.app` (the installer *copies* `assets/YRVI.icns` into the bundle **and** stamps a custom Finder icon via `NSWorkspace.setIcon:forFile:`), while `git pull` only updates the repo's copy. `scripts/install-startup-app.sh` is never called from `yrvi-build.sh` or `api.py`, and the upgrade runs **inside the api container**, which mounts only `.:/host_repo` — it has no `/Applications` and no AppKit. The step is therefore unautomatable by construction, and v5.2.63's changelog note reached nobody. `api.py` now carries an `UPGRADE_NOTES` table keyed by the version that introduced a step; an upgrade crossing that version emits the note **once** through the existing `_send_discord_alert` chokepoint, so it lands in the dashboard bell **and** Discord — the only channel that reaches a standalone box. Selection is half-open — `current < noted <= latest` — so a box jumping 5.2.62 → 5.2.65 still gets 5.2.63's note, while one already on 5.2.64 stays quiet. Versions compare **numerically**, not as strings (`5.2.9` → `5.2.65` correctly fires; a string compare reads `"9" > "6"` and misses it), and an unparseable version (`"unknown"`) yields no note rather than raising. Emitted **after the `git pull`, before the build**: these notes describe host-side steps that depend only on the pulled files being on disk, so they are already actionable, they stay valid even if the build later fails, and the alert is safely written before the build restarts the api container. A send failure is caught and logged — it can never abort an upgrade.
- **The only note today is 5.2.63's launcher icon** (`bash scripts/install-startup-app.sh`, then drag the Dock item out and back — the Dock will not reload an icon in place). It is cosmetic; trading is unaffected. **Boxes already past 5.2.63 will not receive it** — correctly, since the note is for the upgrade that crosses it — so any box upgraded before this release needs the script run by hand once.

## [5.2.65] — 2026-07-15
### Fixed
- **The alerts bell opens over the dashboard again, instead of being trapped behind a scrollbar.** v5.2.62 added `lg:overflow-x-auto` to the status bar so its right-hand items stay reachable in a narrow desktop window — the bar genuinely carries more content than it has room for (measured 1356px of content in 1072px at 1280). That fix is load-bearing and stays. The side effect is a CSS rule that is easy to miss: **when `overflow-x` is `auto` and `overflow-y` is `visible`, the spec computes `overflow-y` to `auto` as well** — a box cannot scroll one axis and overflow the other. The 48px-tall bar therefore became a scroll container in *both* directions, and the bell's absolutely-positioned 384×448 panel, being a child of that bar, was clipped inside it and reachable only by scrolling. Confirmed in the live DOM rather than by eye: `getComputedStyle(bar).overflowY === "auto"` though the code only ever sets `overflow-x`, and `clientHeight` measured 41 against a 48px bar — a scrollbar eating 7px. `AlertsBell.jsx` now renders the panel through a **portal to `document.body` with `position: fixed`**, anchored to the bell's rect, which escapes *any* ancestor's overflow — so the bar keeps its scrolling and no future dropdown placed in it hits this again. The portal requires two things it did not before: outside-click now checks the panel ref as well (the panel no longer lives inside the bell's wrapper, so the old `contains` check alone would never close it — Esc closes it too), and the right-anchor is **clamped to the viewport**, because on a phone the bell is not the rightmost item and an unclamped `right: innerWidth - bell.right` hung the panel 34px off the **left** edge. Verified in-browser at 1280 (fixed, child of `<body>`, 384×448, fully in viewport, floating over the dashboard) and at 375 (clamps to 359px, 8px from each edge, no horizontal page scroll), with outside-click, Esc, internal list scrolling, and re-placement on a real `resize` event all confirmed working.

## [5.2.63] — 2026-07-15
### Fixed
- **The "YRVI Startup" launcher icon now looks like a macOS app icon instead of a sticker — and the corrupted logo asset behind it is replaced.** `assets/yrvi_logo.png` was not the logo: it was a **screenshot of the logo taken with the image editor's transparency checkerboard visible**, with the checkerboard baked in as pixels. It had no usable alpha channel (`CGImageSource` reports `alphaInfo=noneSkipLast`); the "transparency" was two alternating near-white greys. A scan across the background shows it plainly — `253 253 255 248 244 244 245 254 254 255 245 245 244 244 254 254 254 243 …`. Note that `sips -g hasAlpha` reports "yes" for this file purely because it is 32-bit; the fourth channel is ignored padding. The consequence: the Dock icon was a **hard-cornered near-white square sitting among rounded squircles**, which is why it looked out of place. It was never the wrong size — measured against `NSWorkspace.icon(forFile:)` (the call the Dock itself makes), the old icon filled 83.2% of its canvas, identical to Calendar and Mail.
- The asset is replaced with the **real artwork, which was already in the repo** at `yrvi-app/public/yrvi_logo.png` (`alphaInfo=.last`, true alpha, background reads `A=0`). The two files are now identical. The dashboard sidebar has always used the good copy, so it was never affected.
- `assets/YRVI.icns` is rebuilt as a proper macOS app icon: a **white squircle tile on Apple's grid** (824-of-1024, ~185px corner radius) with the logo composited inside at 696/1024, rendered at all ten iconset sizes from the source rather than downscaled from a single master. That matches the installed dashboard web-app icon's proportions — measured 267px of logo vs its 269px, on identical 412px tiles — so the launcher and the app it launches read as a matched pair.
- **Note:** an already-installed app keeps its old icon until you re-run `bash scripts/install-startup-app.sh`. Copying the `.icns` into `Contents/Resources` is **not** enough — the installer also sets a custom Finder icon via `NSWorkspace.setIcon:forFile:`, which lives in a resource fork on the bundle's `Icon\r` file and **overrides `CFBundleIconFile`**. The Dock additionally will not reload an icon in place: remove the item from the Dock and drag it back.

## [5.2.62] — 2026-07-14
### Fixed
- **The dashboard is now usable on a phone — the sidebar no longer eats half the screen, and the stat cards stop truncating.** The layout was desktop-only: `App.jsx`'s sidebar was `w-52 shrink-0` (208px, hardcoded, never yields), which on a 390px iPhone consumed **48% of the width** before anything else rendered. With `main`'s `p-6` on top, real content got ~174px — so `grid-cols-2` stat tiles were ~85px each and **Net Liq rendered as "$242,16"**, cut off mid-number. Under `md` (768px) the sidebar is now a slide-over drawer behind a hamburger in the status bar, with a tap-anywhere backdrop, closing automatically on navigation; `main` padding drops to `p-3`. That returns ~406px of content — and the truncation fixed itself with no change to any card. The status bar also carried ~1174px of content into 390px with no scroll container, so it silently clipped: the account-value/unrealized/buying-power/settled-cash block is now hidden under `md` (every figure is already a Dashboard card, so it was pure duplication), the account number is hidden under `md` (it costs ~70px and it's an account number on a screen you read in public), and the health pills became the only flexing/scrolling element so that the **LIVE/PAPER badge, alerts bell, and theme toggle stay pinned and visible at any phone width** — verified down to 375px (iPhone SE). You must never have to swipe to find out whether you're looking at live money.
- **Desktop is unchanged, by construction.** Tailwind is mobile-first, so every existing behaviour was moved behind `md:` and only the base (mobile) classes changed. Verified at 1280px against the pre-change build: sidebar `208px`/`position: static`/identity transform/left edge `0`, `main` padding `24px`, hamburger `display: none`, status bar `overflow-x: visible` with the account block and account number both present — all identical. (The status bar's own overflow at exactly 1280px is **pre-existing** — measured at 1232px of content in 1072px on the original build too — and is neither fixed nor worsened here.)
## [5.2.61] — 2026-07-14
### Fixed
- **The Secrets Setup service is no longer reachable from your local network — it now binds to loopback like every other YRVI service.** `docker-compose.yml` published the `secrets` container as `"8001:8001"`, with no `127.0.0.1:` prefix, so `http://<your-box-lan-ip>:8001` served the **YRVI — Secrets Setup** UI to *any* device on the same network — a guest laptop, a phone, a smart TV, an IoT gadget. This is the service that fronts your IBKR credentials. Every other service (`api`, `web`, `ib_gateway`, `view-gateway`) was already correctly bound to `127.0.0.1`; `secrets` was the lone exception, and had been since the container was introduced in v1.3.0-beta (`47f6a70`) — an oversight, not a design choice, with no comment or code depending on it. Now `127.0.0.1:8001:8001`, plus a comment recording why so it isn't "fixed" back. **Nothing breaks:** every in-stack consumer (`secrets_client.py`, `api.py`, `docker/view-gateway/entrypoint.sh`) reaches the service as `http://secrets:8001` over the Docker network, which never used the host port mapping; the documented setup flow (`http://localhost:8001` and the dashboard's Secrets page) is loopback and unaffected. The `host="0.0.0.0"` inside `docker/secrets_service/main.py` is correct and unchanged — that is the container binding its own interface, and the host mapping is what governs exposure. **Found while auditing what a Tailscale overlay would expose;** the LAN exposure long predates that and applies to every box. **Requires the dashboard upgrade to take effect** — until you upgrade, port 8001 stays open on your LAN.

## [5.2.14] — 2026-06-29
### Changed
- **The dashboard upgrade now rebuilds and restarts the ENTIRE stack, not just `api`/`scheduler`/`web` — closing a silent-drift gap.** Since v5.2.13's resilience fix, the `all` build path only rebuilt those three services; `secrets` and `ib_gateway` were never rebuilt, so source changes to the secrets service or the gateway (or a newer upstream TWS) would silently not deploy while the dashboard still reported success. `scripts/yrvi-build.sh` now builds + restarts all five services in dependency order — **`secrets` first** (rebuilt, force-recreated, then *gated on a healthy status* before anything that depends on it starts), then **`ib_gateway`** (built with `--pull` so a routine upgrade auto-adopts a newer upstream TWS/gateway image when one is available — the volume-shadow + JRE-pointer self-heals in `docker/ib-gateway/entrypoint.sh` recover any version skew on first boot), then `scheduler`, `web`, and `api` last (via the existing self-restart sidecar). Each service keeps v5.2.13's per-service `timeout` guard and `failed_services` reporting, so the build resilience is preserved — a stuck or crashed build of any one service still can't block the others. **Note:** because every upgrade now restarts the IB Gateway, the live box will prompt for IB Key 2FA on each upgrade — the upgrade confirm dialog now shows an up-front reminder in live mode.

## [5.2.13] — 2026-06-29
### Fixed
- **The "all" self-upgrade no longer leaves the app stuck on the old version when one image's build hangs or fails.** `yrvi-build.sh`'s `all` path used to run a single `docker compose build` for api+scheduler+web together; a real-world incident showed `web`'s `npm run build` hang partway through, and because that's one atomic command under `set -euo pipefail`, the whole script died there — even though api and scheduler's images had *already* finished building successfully. Phases 2/3 (recreating the containers) never ran, leaving every service on a stale image with no clear failure signal beyond the dashboard's blind 5-minute timeout. `scripts/yrvi-build.sh` now builds and restarts `scheduler`, `web`, and `api` independently, each wrapped in a portable `timeout`/`gtimeout` guard (falls back to no timeout if neither binary exists, e.g. on macOS) so a hang is bounded the same as a crash — one stuck service can no longer block the others. The script writes `/data/upgrade_result.json` with the list of any failed services; `api.py`'s `/api/upgrade/log` surfaces it as `failed_services`, and the dashboard (`StatusBar.jsx`) now treats that as the authoritative failure signal instead of only checking the api container's own version — so a partial upgrade (e.g. api succeeds, web fails) is reported accurately instead of flashing "done". A softer, non-alarming "build is taking longer than expected" notice (`slow`, 240s of log silence) was also added, tuned to avoid false-positiving on legitimately slow npm/vite builds on resource-constrained boxes.

## [5.2.12] — 2026-06-29
### Added
- **The dashboard now shows live "Working on X" progress for the *scheduled* Monday run, and hides the Next-Execution countdown until the whole workflow finishes.** Previously only the manual **Run Now** button surfaced live status, and even the scheduled run's progress feed only covered the CSP phase — so the multi-minute wheel-check phase (selling covered calls) showed nothing, and the Dashboard's countdown immediately rolled over to *next* Monday the instant the job fired, making an in-progress run look already done. Two changes fix this: (1) `scheduler.run_pipeline` now writes the `/data/run_progress.json` feed from the very first second (flipping `executing: true` before any IBKR work) and passes its `progress_callback` into `run_wheel_check`, so per-ticker CC/sell activity streams just like the CSP phase, tagged with the current phase (`wheel check` → `CSP pipeline`). (2) The Dashboard polls `/api/run-status` every 5s and, while a run is executing, swaps the "Next Execution" countdown card for a live progress card — current phase, the ticker being worked, the stage (e.g. "selling CC $250 (δ0.22)"), and a row of completed-step chips. When the run ends the countdown returns and the dashboard refetches so the new weekly results show. Works for both scheduled and manual runs; the error path clears the feed so a failed run can't strand the card on "executing".

## [5.2.7] — 2026-06-29
### Changed
- **The Discord feedback webhook is no longer shown as a configurable secret, now that it's auto-populated.** Since v5.2.4 the feedback form works out of the box via a baked-in default, so the **Discord Feedback Webhook URL** row is removed from the Secrets page, and the Help-page "Report a Bug or Request a Feature" box no longer tells first-timers to grab the webhook URL from `#yrvi_secrets` and add it in Secrets. The secret is hidden in the UI (filtered in `Secrets.jsx` `deriveSecrets`), not deleted from the backend — a box can still override the feedback channel programmatically via the `discord_feedback_webhook_url` secret if ever needed.

## [5.2.6] — 2026-06-29
### Fixed
- **The `X-Trading-Mode` header on screener calls now reports paper/live correctly instead of "unknown".** The v5.2.5 identity header read the trading mode from `/data/gw_trading_mode`, but that durable file only gets written when the mode is *toggled* via the dashboard — a box that's been paper (or live) since setup never writes it, so the header logged `unknown` (confirmed live: the paper box's first v5.2.5 screener call logged `mode=unknown` while `install_id` and `version` came through fine). `app_identity.get_trading_mode()` now reads `trading_mode` from `settings.json` (the app's actual source of truth, with `settings_default.json` as baseline) and only falls back to `/data/gw_trading_mode` then `unknown`. The `install_id` / `app_version` parts of v5.2.5 were already correct.

## [5.2.5] — 2026-06-28
### Added
- **Each box now sends an anonymous identity on its screener-API calls, so we can count unique installs and attribute traffic.** The screener service (the Render `ledger_sync_api`) sees every box, but until now every box authenticated with the same shared secret, so they were indistinguishable — there was no way to tell how many boxes are running or which one a call came from. `screener.py` now attaches three headers to its requests: `X-Install-Id` (a random UUID minted once and persisted to the durable `/data/install_id`, surviving upgrades — anonymous, no account info), `X-App-Version` (the `VERSION` file), and `X-Trading-Mode` (paper/live from `/data/gw_trading_mode`). The Render side logs these, so its admin view can show unique boxes, per-box version/mode, and last-seen. All reads are best-effort (`app_identity.py` guards every file access), so a missing `/data` file never breaks a screener run; a box that can't persist the id just uses an ephemeral one for that run. Pairs with the screener-side request logging (who's calling + flood/probe visibility) added on the Render service.

## [5.2.4] — 2026-06-28
### Changed
- **The Discord feedback form now works out of the box on every box — no per-box secret needed.** The Help-page bug/feature feedback form posts to a Discord webhook resolved as: per-box `discord_feedback_webhook_url` secret → `DISCORD_FEEDBACK_WEBHOOK_URL` env → a hardcoded default. That default was empty, so each new box (and the friend boxes we can't reach) had to manually paste the webhook URL from `#yrvi_secrets` into Secrets before feedback would send; until then the form returned a 503. The default is now the shared You Rock Club feedback channel webhook, so feedback works immediately on a fresh box. A box can still override where its feedback lands by setting its own `discord_feedback_webhook_url` secret — the secret and env still win over the default. The Secrets page description for that row was updated to say it's pre-configured and only needs setting to redirect feedback elsewhere (otherwise a fresh box shows "Missing" on that row even though feedback works).

## [5.1.6] — 2026-06-27
### Fixed
- **IB Gateway now self-heals a broken Java pointer after an upgrade — the failure that left yrvip's gateway crash-looping on the 10.48.1c upgrade.** The entrypoint already restores a TWS version the settings volume shadows (the "can't find jars" exit 4). This is its cousin one layer down: IBC finds the jars but can't find the *Java runtime*. IBC locates the JRE from install4j's `pref_jre.cfg` (preferred) or `inst_jre.cfg` (fallback) in the version's `.install4j` dir. The 10.48.1b install shipped a valid `pref_jre.cfg` (→ a real `/usr/local/i4j_jres/...` JRE) and worked; the 10.48.1c install shipped **no** `pref_jre.cfg`, so IBC fell back to `inst_jre.cfg`, which still pointed at the install-time temp dir `/tmp/setup/ibgateway-10.48.1c-...sh.NNNN.dir/jre` — gone at runtime — and the gateway died on **"Can't find suitable Java installation"** (exit 1), which a Restart Gateway click can't clear because the broken pointer is baked into the volume. The entrypoint now runs `self_heal_jre_pointer` on every start: if the current JRE pointer is missing or dead, it repoints `pref_jre.cfg` at the bundled JRE that sits right beside the jars (`<version>/jre`, always present in the volume and verified runnable). Idempotent — a pointer that already resolves to a working `java` is left untouched (so 10.48.1b's real-path pointer is preserved). This recovers automatically on the next upgrade for every box, including the standalone friend boxes we can't reach (David's and Scott's), and the live box. A Discord alert is sent when it repoints.

## [5.1.5] — 2026-06-27
### Fixed
- **StatusBar LIVE/PAPER badge and "N wheels" text are now readable in light mode.** Both carried dark-mode-only colors — the LIVE/PAPER mode badge used a dark translucent fill with `*-400` text, and the wheel-count used `text-yellow-400` — so in light mode they were pale and low-contrast. Added light-mode classes (`bg-*-100 / text-*-700 / border-*-300` for the badge, `text-yellow-600` for the wheel count) with the dark styles moved behind `dark:` variants. The LIVE badge keeps its `animate-pulse` flash.

## [5.1.4] — 2026-06-27
### Fixed
- **CC Status badges are now readable in light mode.** The `open` (green) and `pending` (yellow) badges in the Wheel Holdings table — on both **This Week** and the **Dashboard** — only carried dark-mode colors (a dark translucent fill with `*-400` text). In light mode that rendered as pale text on a dark-tinted pill, which was hard to read. Added light-mode classes (`bg-*-100 / text-*-700/800 / border-*-300`) with the existing dark styles moved behind `dark:` variants, so each badge has proper contrast in both themes.

## [5.1.3] — 2026-06-27
### Fixed
- **Weekend CC preview no longer false-flags a "sell shares" on an account without weekend market data.** On the live box the Saturday/Sunday preview uses the delayed-frozen feed, but the live IBKR account has no weekend data entitlement, so `reqMktData` returns a NaN stock price. A NaN is *truthy* in Python, so it slipped past the `current_price > 0` guard in `_find_cc_strike` and collapsed the strike-scan floor back to the assigned (cost-basis) strike — scanning only deep-OTM calls. Most of the time those return no greeks and the holding is correctly **deferred** (⏳ "priced Monday at open"); but if even one stray far-OTM strike returned frozen greeks (all delta < 0.20), the holding was reported as **"no viable CC → sell shares"** — a scary, misleading plan (e.g. AAOI showing "sell 200 sh, P&L -$5,148"). `_find_cc_strike` now treats a NaN/≤0 stock price as `CC_NO_DATA` (defer and keep the shares), so a dead/unentitled feed always defers instead of occasionally fabricating a sell. No effect on the paper box (which has full data) or on the real Monday 9:55 run (which uses live market-hours data). The actual Monday behavior for an underwater name is unchanged: write a below-cost ~20-delta CC and keep the shares.

## [5.1.2] — 2026-06-24
### Changed
- **The StatusBar "Restart Gateway" button now waits out the normal login window before appearing.** In 5.1.0 the button showed the instant IBKR was disconnected — including the minute or two a gateway is *normally* offline while it logs back in after an upgrade, nightly restart, or soft restart. That tempted an operator to "fix" a gateway that was already recovering — and on a live account a needless click means a needless IB Key 2FA push (and a logged-out gateway if nobody approves it). The button is now suppressed for the first ~2 minutes of a disconnection (the watchdog itself waits 10); during that window the StatusBar shows a calm spinning **"Gateway connecting…"** hint instead, so it's clear that waiting is the right move. Past ~2 minutes — i.e. actually wedged — the red **Restart Gateway** button appears as before. A manual restart resets the clock, so clicking it drops back to "connecting…" rather than immediately re-offering the button. The always-available Help → System Diagnostics button is unchanged (immediate, since navigating there is a deliberate act).

## [5.1.1] — 2026-06-24
### Changed
- **Alerts bell now shows an absolute timestamp next to the relative one.** Each alert previously read only "39m ago" / "11h ago", which is ambiguous — an "11h ago" can't tell you whether it fired this morning or yesterday evening. Each row now reads e.g. `9:29 PM · 39m ago` (time-only for today's alerts, `Jun 24, 9:29 PM · …` for older ones), with the exact full date+time on hover.

## [5.1.0] — 2026-06-24
### Added
- **One-click "Restart Gateway" button** so a non-technical operator can recover a wedged gateway without a terminal. When the watchdog can't self-heal and pages you, the old instruction was `docker compose --env-file .env.compose restart ib_gateway` — useless to anyone who can't (or won't) open a shell, especially on the Windows boxes. There's now a **Restart Gateway** button on the **Help → System Diagnostics** page (next to Reset Installation), and one that appears in the top **StatusBar** the moment the gateway goes unreachable. Both POST to the new `/api/gateway/restart` endpoint, which runs `docker restart ib_gateway` from the api container (via the already-mounted `docker.sock`). A full restart re-runs login — automatic on paper, an IB Key 2FA push on live (the button warns first). It's deliberately exempt from the watchdog's auto-restart cooldown (a human clicking is intentional) but records the restart so the watchdog won't immediately fire another on top of it. The StatusBar button is suppressed when the gateway is `locked`/`failed`, where a restart would only risk a deeper lockout.

### Fixed
- **Watchdog now escalates to a full restart when the IBC command server is unreachable — instead of paging and giving up.** This is exactly the gap that left yrvip wedged: a hung API listener (port open, handshake dead) is normally cleared by an IBC *soft* restart, but the soft restart goes through IBC's command server (port 7462) — and when that command server is *also* down, the watchdog used to immediately page a human and stop, never reaching the `docker restart` that the api container is perfectly capable of running. It now falls straight through to a full restart (gated by the same cross-episode cooldown / lockout guard), so this class of wedge self-heals with no human.
- **Operator-facing gateway alerts now point at the dashboard button** ("open the dashboard → Help → Restart Gateway") instead of a bare docker command, with the docker command kept as a labeled advanced/fallback line. Routed through a single shared hint string so every gateway page stays consistent.

## [5.0.5] — 2026-06-23
### Fixed
- **"Gateway Version" diagnostic row now actually populates.** In 5.0.4 the gateway entrypoint tried to publish `$TWS_MAJOR_VRSN` to `/data/gw_tws_version`, but the gateway container runs as uid 1000 and `/data` is root-owned (the gateway only ever *reads* from it) — so the write failed with "Permission denied" and the row never appeared. Reworked: the API now reads the version straight from the `ib_gateway` container's env via `docker inspect` (it already shells out to `docker` for restarts/logs). Bonus: `docker inspect` works even when the container is **stopped**, so the running TWS version is visible exactly when you need it most — during an exit-4 version-skew crash. Dropped the broken entrypoint write.

## [5.0.4] — 2026-06-23
### Fixed
- **Diagnostics no longer cries "Options Data — need a paid OPRA subscription" on a perfectly healthy live account.** The options-data check probes a near-the-money SPY put to confirm bid/ask/greeks are flowing. To find the contract it called `reqSecDefOptParams`, which returns *multiple* SMART chain entries — including a degenerate single-strike/single-expiry artifact (observed live: one lone `2026-09-11 $672P`). The check grabbed the **first** SMART entry, which was that artifact, so it ended up probing a far-dated, ~9%-OTM strike that legitimately has no resting quote — then reported the empty bid/ask as a missing market-data subscription. It now picks the **richest** chain (most strikes, then expirations), so it probes a liquid ~3%-OTM strike on the next Friday and correctly sees the real-time quote. (Verified on the live account: real-time SPY stock *and* options quotes were flowing the whole time — e.g. `06/25 735P` bid 3.16 / ask 3.18 — the alarm was purely a bad contract pick.)
- **SPY price in diagnostics no longer always says "(delayed)".** The label was hardcoded; it now reflects the ticker's actual `marketDataType` (real-time / frozen / delayed / delayed-frozen), so live accounts with a real-time subscription are labeled correctly.

### Added
- **"Gateway Version" row in System Diagnostics** — shows the running IB Gateway / TWS build (e.g. `10.48.1b`). The gateway entrypoint now publishes `$TWS_MAJOR_VRSN` to `/data/gw_tws_version` on startup (the IBKR API only exposes the protocol `serverVersion`, not the Gateway build), and the diagnostic reads it back. Reflects the version actually running after any v5.0.3 self-heal — so a future version skew is visible at a glance instead of surfacing as a mystery exit-4 crash.

## [5.0.3] — 2026-06-23
### Fixed
- **IB Gateway now self-heals a TWS version that an upgrade left shadowed — no more "can't find jars folder" exit-4 crash after updating.** The gateway image is built `FROM ghcr.io/gnzsnz/ib-gateway:latest`, and the TWS/Gateway jars install under `/home/ibgateway/Jts` — which is also a *persistent named volume*. Docker only seeds a named volume from the image when the volume is empty, so when a dashboard upgrade rebuilds the image and `latest` has bumped the bundled TWS version (e.g. 10.47.1e → 10.48.1b), the already-populated volume keeps the **old** version and shadows the new jars baked into the image. IBC is told (via `TWS_MAJOR_VRSN`) to launch the new version, can't find its jars in the volume, and the container exits 4 with `Error: Offline TWS/Gateway version <X> is not installed: can't find jars folder` — nothing ever binds the API port, so the dashboard just sees a dead gateway. (This looks like a 2FA/login lockout, which also exits 4, but it isn't — no login is ever attempted.) The Dockerfile now stashes a copy of the install at `/opt/tws-baked` (outside the volume), and `entrypoint.sh` copies the expected version out of that bake into the volume on startup if it's missing. The result: an upgrade that bumps TWS now repairs itself on the next gateway start — automatically, with no SSH access to the box and (on paper) no re-login. Idempotent; a one-time `🔄` Discord/in-app alert is posted when a restore happens. Live boxes still need their usual 2FA on the post-upgrade gateway start, but the version skew no longer blocks startup.

## [5.0.2] — 2026-06-23
### Fixed
- **Diagnostics now polls up to 30s for delayed options data** instead of giving up immediately, so the gateway connectivity check no longer reports missing bid/ask on feeds that publish on a delay.

## [5.0.1] — 2026-06-23
### Changed
- **Removed the duplicate top "Run Screener" button on the This Week page.** The header had a "Run Screener" button right next to "Run Now", plus a second "Run Screener Now" button in the empty-state card below — two controls for the same action. Dropped the top one; the empty-state "Run Screener Now" remains, and the green "Run Now" stays in the header. (To preview again after results show, navigate off the page and back — it re-renders the empty state.)
- **Removed the redundant "Prem/Contract" column from the IBKR Holdings table.** Now that Avg Price is shown per-share for options (5.0.0), Prem/Contract showed the same per-share entry premium — and Avg Price is the better source (it comes from IBKR's cost basis, so it's always populated, whereas Prem/Contract was only filled for app-executed trades). Dropping it reclaims horizontal space. Total Premium (the aggregate) is unchanged.

## [5.0.0] — 2026-06-22
### Added
- **Exclude holdings from the wheel** — you can now tell the fund to leave a stock completely alone. A new **Exclude** checkbox next to each stock in the dashboard's IBKR Holdings table (and an **Excluded Tickers** field in Settings → Screener Filters for names you don't yet hold) marks a ticker as off-limits. An excluded ticker is *never traded by the app*: no new cash-secured puts, no covered calls, never sold/liquidated, and — critically — **never adopted into `wheel_holdings`**. This covers the main use case: a stock you bought outside the app as a long-term hold that the wheel would otherwise pick up (via Saturday assignment detection or the Monday Step-0 sync) and start writing covered calls on. Existing shares and premium are left untouched; unchecking restores normal handling. The exclusion is enforced across the CSP screener (`get_top_targets`), both wheel adoption paths (`detect_assignments` + `run_wheel_check` Step 0), the per-holding wheel loop, and the daily risk monitor. The retention/skip screener set (`get_all_candidates`) is deliberately left unfiltered so an excluded held name is never misread as "dropped from screener" and force-sold. New endpoint: `POST /api/excluded-tickers` (single-ticker toggle); `GET /api/positions` now returns `excluded_tickers`.
- **Current price column in the IBKR Holdings table** — the dashboard holdings table now shows the live market **Price** next to **Avg Price**, so entry cost and current price sit side by side. The value (`marketPrice`) was already computed by the API per position; it's now surfaced.
- **Implied volatility at execution ("Entry IV")** — covered calls and cash-secured puts now record the option's implied vol at fill, captured from the same greeks snapshot used for the live delta check (falls back to the screener's ATM IV if IBKR returns no IV). Shown as an **Entry IV** column in the IBKR Holdings table (next to Entry δ) and on the Open Positions cards, matching how Entry δ and Buffer are displayed. Persisted to `trade_log.json` as `iv_at_entry` and returned via `GET /api/positions`; historical/backfilled rows use the screener's `iv_atm`.

## [4.3.0] — 2026-06-22
### Added
- **Min OI Notional slider in the Liquidity Filters settings card** — the open-interest floor (added in 4.2.0) is now tunable from the dashboard ($250K–$5M, default $1M) instead of being a code-only constant. Hot-reloads like the spread thresholds.
### Changed
- **CCs are now written *through* earnings by default** — `wheel_cc_ignore_earnings_filter` now defaults to **true**. Previously a wheeled holding with earnings inside the Mon–Fri window was force-sold at market to dodge the gap; the wheel's intent is to keep the shares and keep collecting premium, so the default now keeps the position and writes the covered call. Set the toggle OFF to restore the old sell-before-earnings behavior. No effect on new CSP entries. NOTE: boxes that previously saved this setting OFF keep their saved value — flip the toggle ON and Save once after upgrading to adopt the new default.
- **Dropped the redundant word "Filter" from settings labels** — the section already groups them as Filters, so "Earnings Filter" → "Earnings Window" and "Ignore Earnings Filter for Wheel CCs" → "Ignore Earnings for Wheel CCs".

## [4.2.0] — 2026-06-22
### Changed
- **Open-interest gate is now notional-based, not a flat contract count** — replaced `MIN_OPEN_INTEREST = 100` with a price-neutral floor: `OI × strike × 100 ≥ min_oi_notional` ($1M default) plus a small absolute `min_oi_floor` (10) to reject totally-dead strikes. A flat contract count penalized high-strike underlyings — the same dollar liquidity shows up as fewer contracts on a $300 name than a $30 one. Live example: BE $302.50 had OI 76 (= $2.30M notional) and was wrongly skipped, while CRDO $265 at OI 115 (= $3.05M) passed only because of its lower strike; BE the underlying is liquid (OI 3,808 on the prior week's expiry — the low count was a fresh-weekly artifact). Thresholds hot-reload from settings.
### Fixed
- **Discord results card mislabeled open-interest skips as "spread too wide"** — an `oi` skip reason fell through to the default skip label and reported "skipped — spread too wide", hiding the real cause (this is what misdiagnosed a BE skip). It now reads "open interest too thin (OI N, $X notional)" with a matching footnote.

## [4.0.0] — 2026-06-21
### Added
- **In-app alert feed — the dashboard is now self-observing (v4 foundation)** — until now every operational alert (gateway down, API wedge, login failed/locked, auto-restarts, weekly results) went *only* to Discord; if the webhook was unconfigured or you weren't in that channel, the app itself told you nothing. v4 makes the dashboard a first-class, standalone record. Every alert that flows through the single `_send_discord_alert` chokepoint (all ~24 call sites, no per-site changes) is now also persisted to a capped ring buffer (`/data/alerts.json`, last 200) and surfaced via a bell in the status bar with an unread badge colour-coded by severity (🚨/❌/🔒 critical, 🔄/⚠️ warning, ✅ resolved, derived from the emoji each alert already carries). The bell dropdown shows recent history newest-first with relative timestamps; opening it marks the feed seen (unread tracked per-browser in localStorage, so the api never writes on a plain view), and a Clear action wipes history. New endpoints: `GET /api/alerts` (newest-first + `latest_id` for the client-side unread count) and `DELETE /api/alerts`. The in-app record happens first and unconditionally, so the feed works even with Discord down or unconfigured — Discord and the in-app feed are complementary (push when away vs. context when in the app), not either/or.
- **Standalone by design** — each box keeps its OWN feed; there is no cross-box aggregation or central management box. Live and the paper boxes run on different IBKR accounts and must not see each other — per-box feeds keep the security and ops boundary clean. File-backed (not in-memory) so the history survives the api restarts that happen on trading-mode switches and upgrades, which is exactly when you'd want it.

## [3.9.22] — 2026-06-21
### Added
- **Watchdog self-heals IBKR's routine token-expiry dialog via a capped full restart** — periodically (often over weekends, account-keyed so every box trips at once) IBKR invalidates the auto-login session token and the gateway parks on *"The security tokens associated with your login credentials have expired … Please manually enter your username and password."* The API port stays refused with the gateway `LOGGED_OUT`. The v3.9.21 IBC soft restart can't clear this — it reuses the dead session token and relaunches into the same dialog — so the watchdog used to just page for a manual restart. The gateway-port-down branch now self-heals: on a persistent outage it fires **one** full `docker restart ib_gateway` (gateway container only, so the api-hosted watchdog stays alive to confirm recovery), which re-runs IBC's login from scratch and clears the dialog. Validated on YRVIP paper 6/21: gateway wedged on this dialog for 2 days → gateway-only full restart → "Login has completed" with no 2FA → API port back. **Paper** re-logs in automatically (no 2FA); **LIVE** advances to the IB Key 2FA prompt and the alert tells you to approve on your phone. The handshake-dead branch also escalates a failed soft restart to one full restart before paging.
- **Lockout guard on auto full-restart** — a repeated restart loop would be a string of fresh login attempts and could lock the IBKR account (worse on live). Two guards make that structurally impossible: at most **one** full restart per outage episode (the episode only resets after the API actually reconnects, i.e. a clean login that resets IBKR's attempt counter), plus a 30-minute cross-episode cooldown. `locked` / `failed` (wrong-password) / exit-4 (version mismatch) / scheduled-restart-window states never auto-restart — they page as before.

## [3.9.20] — 2026-06-18
### Fixed
- **Trading-mode switch wrote `.env.compose` to the wrong (ephemeral) path** — `/api/trading-mode` synced `.env.compose` via `BASE_DIR / ".env.compose"`, but inside the container `BASE_DIR` is `/app`, so it only updated the container-local copy and left the bind-mounted host file (`/host_repo/.env.compose`) stale. After switching the live mini to live, the host `.env.compose` still read `paper`/`4004`. Harmless in normal operation because the shared entrypoint always re-derives the port from `/data/gw_trading_mode` (the real source of truth), but it left the `.env.compose` fallback wrong — so a plain `docker compose up` before the durable file existed would silently land on paper. The sync now targets `/host_repo/.env.compose` when present (matching the upgrade / reset-gateway code paths), falling back to `BASE_DIR` for non-containerized dev.

## [3.9.19] — 2026-06-18
### Fixed
- **Trading-mode switch left the api on the old port (screener "Run Now" → connection refused)** — switching paper↔live via the dashboard wrote `/data/gw_trading_mode`, synced `.env.compose`, and restarted the gateway and scheduler, but never restarted the **api** container. Like the scheduler, the api caches `IBKR_PORT`/`TRADING_MODE` from its env at import (`config.py`), so it kept dialing the previous mode's port. After switching the live Mac mini to live (port 4003), the screener pipeline run from the dashboard still connected to the paper port and failed with `[Errno 111] Connect call failed ('172.18.0.4', 4004)`; the scheduler (correctly restarted) was on 4003 the whole time, so Monday trading was unaffected — only on-demand api actions broke. The `/api/trading-mode` endpoint now also restarts the api via a `BackgroundTask` (`_restart_api_self`), deferred ~1.5 s so the HTTP response reaches the client before the container tears down. The shared entrypoint re-derives the correct port from `/data/gw_trading_mode` on the restart, so the api comes back on the new mode's port. The api briefly goes away (~a few seconds) after a mode switch while it restarts — expected.

## [3.9.18] — 2026-06-15
### Fixed
- **Scheduler race dropped CC premium and over-filled CSP slots** — the Monday wheel check (exec−5 min) and the CSP pipeline (exec time) ran as two independent cron jobs only 5 minutes apart. When the wheel check actually sells covered calls it runs the full order-escalation ladder and can take 6+ minutes; on Mon 6/15 (paper) it started 09:55 and didn't finish until 10:01:27, while the CSP pipeline fired at 10:00:00 and read `monday_context` from `state.json` 87 s before the wheel check finished writing it. The pipeline therefore saw the *stale* context (`cc_premium=0`, `active_wheel_count=0`, `reserved=0`) and (a) wrote `weekly_pnl` with `cc_premium=0`, hiding $3,529 of real CC premium from the week's total ($4,631 reported vs $8,160 actual), and (b) treated 0 positions as already deployed — filling 5 new CSP slots instead of 3 (5-position cap − 2 wheel holdings) and sizing them against full `net_liq` instead of holding back the $92,500 reserved for the IONQ/QBTS stock, leaving the account at 7 positions vs the 5 cap. The two jobs are now a single chained job (`run_pipeline` runs the wheel check inline and feeds its in-memory result straight to the CSP pipeline — the same sequence as `monday_runner.run_monday` / the dashboard's Run Now), so the pipeline can never start before the wheel check's results exist. No state.json hand-off, no race.
- **Weekly results never posted to Discord (`KeyError: 'yield_pct'`)** — `post_weekly_results()` formatted the YTD "Best Week"/"Worst Week" lines with a hard subscript `best['yield_pct']` / `worst['yield_pct']`, but week entries written before the `yield_pct` field was added only carry `premium_collected`/`total_realized`. When the best/worst week landed on one of those legacy entries (best = 2026-05-18, worst = 2026-05-11), the lookup raised `KeyError: 'yield_pct'` and the entire weekly results embed was aborted — logged only as `⚠️ Discord weekly results post failed: 'yield_pct'`. Because both the paper Mac mini and the live MacBook share the code and both carry pre-`yield_pct` weeks, neither posted Mon 6/15 results even though the CSPs filled normally (paper 5/5, CSP $4,631). The premium lookups on the same lines already fell back to the old `realized` key; the yield now uses a matching `_week_yield()` fallback that recomputes from the week's premium when `yield_pct` is absent, so the post never crashes. No trade data was lost — `state.json`/`ytd_tracker.json` recorded the week correctly; only the notification was missing.

## [3.9.17] — 2026-06-15
### Fixed
- **Held names force-sold over a borderline put delta (false "dropped screener")** — the wheel check's retention test (`get_all_candidates()`) applied the full *entry* filter set, including the `MAX_DELTA` 0.21 put-delta cap and the 5% buffer floor. Those are strike-selection criteria for opening a *new* CSP, not signals about whether a company we already hold is still wheel-worthy. On Mon 6/15 (paper) this flagged IONQ as "dropped from screener" and planned to sell 700 sh at a ~$2,142 loss purely because its 20-delta put came in at −0.219 vs the 0.21 cap — even though IONQ was still `Wheel-ready` and passed market-cap, buffer (8.4%), DTE, and earnings. Added a `retention=True` mode that skips the entry-only delta/buffer filters (mirroring the existing `market_cap_min` retention override); `wheel_manager` and `risk_manager` now use it for held-position checks so a held name is only dropped on genuine deterioration, not strike-granularity noise.

## [3.9.16] — 2026-06-15
### Fixed
- **Covered calls silently skipped on holiday-shortened weeks (Juneteenth)** — `wheel_manager._next_friday_expiry()` always returned the nominal Friday (e.g. `20260619`) with no holiday awareness. When that Friday is a market holiday the weekly options roll their expiration back to Thursday, so the chain lookup asked IBKR for a date it never lists, `_find_cc_strike()` returned `CC_NO_DATA`, and the fail-safe deferred the CC — mislabeling the cause as "market closed" even though the market was open. On Mon 6/15 this skipped both live CCs (QBTS, ASTS); they were sold manually after the fix for $522 total premium. The CSP path was unaffected because it uses the screener's actual tradable expiry. The expiry now rolls back to the prior trading day whenever it lands on a market holiday (via existing `market_calendar.is_market_holiday()`). Next affected week without this fix would have been Jul 3 (Independence Day observed).
- **CC deferral no longer falsely blames "market closed"** — the `CC_NO_DATA` deferral path (wheel log + Discord) hard-coded "market closed" as the reason, which masked the real cause above (e.g. an unlisted holiday expiry) and made this look like a live data-feed outage. It now reads "CC could not be priced — see reason above / deferred"; `_find_cc_strike()` already logs the specific cause.

## [3.9.9] — 2026-06-09
### Fixed
- **Scheduler dropped Monday's run when the host briefly slept** — the live MacBook Pro runs lid-closed and kept entering macOS "Maintenance Sleep" even on AC, freezing the Docker VM for stretches of seconds to ~18 min. While suspended the scheduler couldn't run, so the heartbeat went stale (every "stale/resumed" Discord alert) and, on Mon 6/8, the box was asleep across the 07:20–07:45 trade window. With APScheduler's default `misfire_grace_time` of 1s, the Discord preview, wheel check, and CSP execution were all silently skipped — no trades ran. The `BlockingScheduler` now uses `job_defaults={"misfire_grace_time": 1800, "coalesce": True}` so a job whose fire time is missed during a brief host suspend still runs on wake (bounded to 30 min so an overnight/weekend sleep can't fire a trade hours late). Host-side fix (disable sleep) applied separately on the live machine.

## [3.4.6] — 2026-06-04
### Fixed
- **Windows setup: secrets browser never opened** — `setup_docker.sh` Step 2 launched the secrets page with `cmd.exe /c start "$URL"`, but Windows `start` treats the first quoted argument as the window title, so it opened an empty window instead of the browser. With no timeout on the secrets wait loop and no CLI fallback, Windows setup appeared to hang at Step 2. Now uses `start "" "$URL"` (empty title) on both the Git Bash and WSL paths so the browser actually launches. Confirmed live on a fresh GEEKOM A5 (Win 11 Pro).

## [3.4.2] — 2026-06-02
### Fixed
- **Weekly IB Key Token panel hidden for paper accounts** — paper logins don't use IB Key 2FA, so the token status, "No weekly token yet" warning, and Refresh Weekly Token button no longer appear in paper mode. Instead a short note explains it applies to live accounts only. The Auto-Update and Reset Installation 2FA warnings are likewise shown only in live mode, since paper restarts never require approval.

## [3.4.1] — 2026-06-02
### Fixed
- **Weekly token "Next reset" mislabeled "ET"** — the reset time was correctly converted to the viewer's local timezone but the label said "ET". It now renders in plain local time matching the "established" line (e.g. "Sat, Jun 6 at 10:00 PM"), with no timezone suffix.
- **"Gateway restarting — check your phone" notice no longer lingers** — the Refresh Weekly Token success message now auto-clears once the token re-establishes, instead of sitting next to the active status.

### Added
- **Auto-Update 2FA warning** — Settings → Software Updates now warns that every update restarts IB Gateway and requires a fresh IB Key 2FA approval. With Auto-Update on, that prompt fires unattended at 3 AM; if unapproved, the gateway stays logged out and trading pauses. Confirmed live: the dashboard upgrade rebuilds the ib_gateway image and recreates the container, so a 2FA challenge fires on every upgrade.
- **FAQ entry** explaining why updates ask for IB Key 2FA and why Auto-Update is risky for unattended (3 AM) runs.

## [3.4.0] — 2026-06-02
### Added
- **Weekly IB Key 2FA token status** — Settings → IB Gateway now shows whether this week's authentication token is active, when it was established, and when the next reset is due (~Sunday 1 AM ET). The API log monitor watches the IBC `autorestart file found/not found` lines and persists the establishment timestamp to `/data/weekly_token_established`.
- **Refresh Weekly Token button** — manually restart IB Gateway to trigger the IB Key phone approval at a convenient time instead of waiting for the nightly auto-restart. Enabled only while this week's token is not yet active; shows a "waiting for IB Key approval…" state and flips to ✅ once login completes. Backed by `POST /api/gateway/refresh-token`.
- **Reset Installation 2FA warning** — the Reset Installation flow now warns that wiping the settings volume also clears the weekly auth token, so a fresh IB Key approval will be required on the next restart.

## [3.0.0] — 2026-05-30
### Added
- **Live trading support** — YRVI now connects to real IBKR live accounts in addition to paper trading. Switch between modes from the Settings page with a single toggle.
- **Paper ↔ Live toggle** — Settings page toggle with CONFIRM dialog, masked account preview, and Discord alert on every mode switch. Gateway restarts automatically with the correct credentials for the selected mode.
- **Live credentials via secrets container** — `tws_userid_live`, `tws_password_live`, and `account_live` are stored in the encrypted secrets container alongside paper credentials. No `.env` file changes required.
- **Green live mode indicator** — header pill and Settings badge turn green + pulse when live trading is active. "Switch to Live" button remains red as a deliberate warning for the action.
- **Amber live mode warning bar** — Settings page shows "Live mode active — all trades use real money" in high-contrast amber (light and dark mode).
- **Reset Installation button always visible** — moved from diagnostics-only to a permanent button in Settings → IB Gateway section for easy access during recovery.
- **Account-scoped positions** — dashboard IBKR Holdings now filters by the configured account, preventing positions from other accounts under the same IBKR login from appearing.
- **Unrealized/Realized P&L display fix** — zero values now show as `+$0.00` instead of "Live account only."

### Requirements
- **IB Key required for live trading** — SMS 2FA is not supported for unattended automation. Enable IB Key (push notification) via the IBKR Mobile app before switching to live. First live login requires a one-time phone approval via VNC; nightly auto-restarts need fresh approval only once per week (Sunday session reset).

### Fixed
- **Live password read from secrets, not env var** — `IBKR_PASSWORD_LIVE` env var check replaced with `get_secret("tws_password_live")` for consistency with all other credentials.
- **Gateway restart uses docker, not launchctl** — `_restart_ibgateway()` now calls `docker restart ib_gateway` (works inside the API container) instead of `launchctl` (macOS host only).
- **Trading mode written to shared volume** — gateway entrypoint reads `/data/gw_trading_mode` override so the correct account credentials are fetched on restart without rebuilding the image.
- **IBKR port uses socat ports** — API connects on 4003 (live) and 4004 (paper) — the socat listener ports — not the raw Gateway ports 4001/4002.

## [2.2.28] — 2026-05-29
### Fixed
- **Startup script no longer reports a false NO-GO on cold start** — `startup.sh` was counting 4 container-not-found failures before running `setup_docker.sh`, then never subtracting them after setup succeeded. The script now re-checks each container after setup and flips fail→pass, then waits up to 60 s for the API to be ready before the health check runs. Result: a clean cold start now shows 15 passed / 0 failed / GO instead of 5 phantom failures.
- **Settings page "Reset to Defaults" now resets all fields** — several settings fields (e.g. Gateway restart time, suppress window) were not included in the reset payload, leaving stale values after a reset. All configurable settings are now covered.

## [2.2.27] — 2026-05-28
### Changed
- **Auto-update test bump** — version bump used to verify end-to-end auto-update flow.

## [2.2.26] — 2026-05-28
### Changed
- **Auto-update delegates git pull + rebuild to API** — scheduler-triggered auto-update now calls `POST /api/version/upgrade` instead of running git and Docker commands in-process, keeping the upgrade path consistent with the manual upgrade button.

## [2.2.25] — 2026-05-28
### Added
- **Scheduled auto-update (opt-in)** — new Settings toggle to automatically pull and rebuild the latest version on Wednesday–Friday at 3 AM; off by default. `auto_update_enabled` added to `settings_default.json`. Scheduler checks at startup and registers/removes the nightly job accordingly.

## [2.2.24] — 2026-05-28
### Fixed
- **Reset Installation no longer fails with volume-in-use error** — the API now stops dependent containers before removing volumes, then removes the gateway container last, preventing Docker "volume is in use" errors during a reset.

## [2.2.23] — 2026-05-28
### Changed
- **Version number appended to all Discord alerts** — every outgoing Discord notification (watchdog, trade, weekly summary) now includes the running version so it's easy to correlate alerts with releases in the log.

## [2.2.22] — 2026-05-28
### Fixed
- **Smarter watchdog Discord alerts for gateway failures** — watchdog now inspects the gateway container state before alerting; distinguishes between container-stopped vs. IBKR-connection-lost scenarios and sends appropriately worded messages for each.

## [2.2.21] — 2026-05-28
### Added
- **One-click Reset Installation** — new button in the System Diagnostics panel (Help page) that stops all containers, removes the `yrvi_data` volume, and re-runs setup; designed to recover from IB Gateway version-mismatch errors that require a clean reinstall of the gateway image.
- `POST /api/reset-installation` endpoint orchestrates the full teardown and delegates to `setup_docker.sh`.

## [2.2.20] — 2026-05-28
### Fixed
- **Diagnostics log snippet chevron defaults to closed** — the expandable log snippet in the Help → System Diagnostics section now starts collapsed so it doesn't push other content off-screen on load.

## [2.2.19] — 2026-05-28
### Fixed
- **Gateway logs always shown in diagnostics** — the `GET /api/diag` endpoint now always fetches the last 30 lines of the gateway container log, regardless of whether the gateway appears healthy, so login errors and version-mismatch messages are visible in the Help page even when the container is running.

## [2.2.18] — 2026-05-28
### Changed
- **Auto-expand log snippet when present** — if `GET /api/diag` returns a gateway log snippet, the Help page now expands the log accordion automatically so members see the relevant lines immediately without an extra click.

## [2.2.17] — 2026-05-28
### Fixed
- **Detect IBC's actual bad-password dialog string** — gateway entrypoint log scan now matches the exact string IBC emits for a wrong password (`"Invalid password"`) in addition to the previously detected lockout strings, so password errors are caught before a lockout occurs.

## [2.2.16] — 2026-05-28
### Fixed
- **IB Gateway check gracefully handles ib_insync connect failures** — `GET /api/diag` now catches `ConnectionRefusedError` and similar exceptions when probing the IBKR API port and downgrades the result to a warning rather than a 500 error, so diagnostics still return usable status when the gateway is mid-restart.

## [2.2.15] — 2026-05-28
### Added
- **Richer IB Gateway diagnostics** — `GET /api/diag` now returns `gateway_container_state` (running/exited/missing), `gateway_log_snippet` (last 30 log lines), and `ibkr_login_status` (connected/login_failed/no_data). Help page renders these with color-coded badges and an expandable log panel.

## [2.2.14] — 2026-05-27
### Fixed
- **Upgrade endpoint resets tracked files before git pull** — `POST /api/version/upgrade` now runs `git checkout -- .` before pulling so stale local modifications to `VERSION` or other tracked files never cause the pull to abort with "local changes would be overwritten".

## [2.2.13] — 2026-05-27
### Fixed
- Version bump (no functional change — internal release tracking).

## [2.2.12] — 2026-05-27
### Fixed
- Version bump (no functional change — internal release tracking).

## [2.2.11] — 2026-05-27
### Fixed
- Version bump (no functional change — internal release tracking).

## [2.2.10] — 2026-05-27
### Added
- **Windows setup guide** — [WINDOWS_SETUP.md](./WINDOWS_SETUP.md) added for GEEKOM A5 and equivalent Windows Mini PCs; covers Git Bash, Docker Desktop, auto-login, Remote Desktop, and full live trading setup.
- `setup_windows.ps1` deprecated — `setup_docker.sh` is now the single setup entry point for macOS and Windows.
- Windows Mini PC added to the live trading hardware table in README; "Windows paper-only" restriction removed.

## [2.2.9] — 2026-05-26
### Fixed
- **Open position cards now show a true execution-time snapshot** — Price, Buffer, Delta, and Yield all reflect the exact state when the option was sold, not Saturday's screener snapshot.
  - `trader.py` fetches the live underlying stock price from IBKR immediately after a fill via new `_get_stock_price()` and stores it as `stock_price_at_entry` in both `state.json` executions and `trade_log.json`. `buffer_pct_at_entry` is now computed from this live price (was previously using the screener's Saturday price).
  - `api.py` joins `trade_log.json` once and surfaces `stock_price_at_entry` and `buffer_pct_at_entry` into the `/api/positions` response (previously these were only used for the IBKR Holdings table).
  - `PositionCard.jsx` prefers execution-time values (`stock_price_at_entry`, `buffer_pct_at_entry`) over screener values (`latest_price`, `buffer_pct`), with graceful fallback to screener data for positions from before this release.

## [2.2.8] — 2026-05-26
### Fixed
- **Open positions card shows actual fill yield, not screener yield** — "Yield" on the Dashboard position card was displaying the screener's projected yield (e.g., 2.21% for BE) rather than the actual collected yield at fill (e.g., 0.89%). The API now computes `fill_yield_pct = fill_price / strike × 100` from the execution record. The card label changes from "Yield" to "Act. Yield" for filled positions to make the distinction explicit. Unfilled/skipped positions still show screener yield.
- **Position card "Delta" now shows entry-time Greek delta** — the stats grid previously showed the screener's planned delta (`pos["delta"]`). It now prefers `delta_at_entry` (the IBKR-measured delta at execution time) from the enriched execution record, falling back to the screener delta when not available. Column renamed "Entry δ" to match the dashboard IBKR Holdings table.
- **`delta_at_entry` included in API `/api/positions` response** — was previously only written to `trade_log.json`; now also surfaced in the enriched execution data returned by the positions endpoint.

## [2.2.7] — 2026-05-26
### Fixed
- **Strike upward adjustment when stock rallies** — `verify_and_adjust_strike` now handles both directions. Previously it only scanned *downward* when a stock fell and delta exceeded the 0.21 ceiling. If a stock rallied between Saturday and Monday (as with BE this week), the screener strike's delta could drop far below target (e.g., 0.13) and the system would execute there anyway. Now a `MIN_DELTA = 0.15` floor triggers an upward scan: the system walks up the option chain to find the highest strike still within the 0.21 cap, maximising premium while staying within risk limits.

### Added
- **Delta shown in Discord execution results** — each filled trade now displays the screener (planned) delta alongside the execution delta in `δplan→actual` format (e.g., `δ0.20→0.13`). Makes it easy to spot drift between Saturday screener and Monday open. The `delta_at_entry` field is now written into `state.json` executions (it was previously only in `trade_log.json`).

### Changed
- **Dashboard "Delta" column renamed to "Entry δ"** — clarifies that the value shown is the Greek delta of the option at entry time, not a plan-vs-actual price difference.

## [1.23.0] — 2026-05-24
### Changed
- **Apply to Gateway now restarts the container immediately** — writes the new restart time to a shared volume file (`/data/gw_auto_restart_time`), then issues `docker restart ib_gateway`; gateway entrypoint reads the override on every startup so the change persists across future restarts without editing `.env.compose`
- Gateway entrypoint (`docker/ib-gateway/entrypoint.sh`) reads `/data/gw_auto_restart_time` override before starting IBC, exporting it as `AUTO_RESTART_TIME`
- `yrvi_data` volume now mounted into `ib_gateway` container at `/data` so the override file is accessible to the entrypoint
- Apply to Gateway returns immediately (restart runs in background thread, ~30–60s); success message updated to reflect that the gateway is restarting

## [1.22.0] — 2026-05-24
### Added
- **IB Gateway settings UI** — new Settings section with a daily auto-restart time picker (7 PM – 2 AM), a restart window slider (10–60 min), and an "Apply to Gateway" button that patches IBC `config.ini` in the running container via `docker exec`
- `POST /api/gateway/patch-restart-time` — patches `AutoRestartTime` in IBC `config.ini` inside the running gateway container
- `auto_restart_time` and `auto_restart_suppress_mins` added to `settings.json` schema and `SettingsUpdate` model; settings take effect on the next watchdog poll with no container restart
- `AUTO_RESTART_TIME` and `AUTO_RESTART_SUPPRESS_SECS` added to `x-python-env` anchor in `docker-compose.yml` so the api container inherits them alongside the gateway

### Fixed
- **Watchdog alert messages are now context-aware** — failures within the configured restart window say "likely the daily restart — a ✅ recovery message will follow" instead of "manual restart required"; failures outside the window keep the original urgent wording
- Removed "2FA or confirmation dialog" assumption from IBKR connection-failure alerts — paper accounts have no 2FA; message now says "slow to reconnect or stuck on a login dialog"
- **Recovery messages now paired with alerts** — `✅ restored` only fires if a prior `🚨` alert was sent for that episode; eliminates phantom recovery messages when the restart window suppresses the outgoing alert

## [1.18.0] — 2026-05-20
### Fixed
- Upgrade reconnect polling timeout increased from 15s to 120s — Docker image builds take 1-2 minutes before containers restart; 15s was triggering a false "Upgrade problem" error while the build was still running
- Upgrade modal phase labels updated to set clearer expectations ("Building & restarting — this takes 1–2 minutes…")

## [1.17.0] — 2026-05-20
### Fixed
- Version badge click now shows feedback in all cases: "✓ Up to date" (green) when current, "Unable to reach GitHub" (gray) if the check fails — previously silent on both

## [1.16.0] — 2026-05-20
### Added
- Clicking the version badge when already up to date briefly flashes "✓ Up to date" in green for 2 seconds — confirms the check ran

## [1.15.0] — 2026-05-20
### Added
- Version badge in status bar is now clickable — click to immediately check for updates; shows a spinner while checking and reveals the Upgrade button if a new version is found

## [1.14.0] — 2026-05-20
### Fixed
- Feedback sender lookup now uses correct secret key `tws_userid_paper` (was `tws_userid`); falls back to `tws_userid_live` then `account_paper` — eliminates "root" showing up from Docker home directory

## [1.13.0] — 2026-05-20
### Changed
- Feedback Discord post now identifies the sender: IBKR username (`tws_userid`) → live username (`tws_userid_live`) → home directory name → "Unknown"

## [1.12.0] — 2026-05-20
### Changed
- Feedback webhook ships with a hardcoded default (`#yrvi-app-feedback`) — works out of the box with no manual secret setup; overridable via `discord_feedback_webhook_url` secret

## [1.11.0] — 2026-05-20
### Added
- Help page feedback form — Bug Report / Feature Request selector + textarea posts directly to `#yrvi-app-feedback` Discord channel via `/api/feedback`; no Discord account needed, never leaves the dashboard
- `/api/feedback` endpoint reads `discord_feedback_webhook_url` secret and posts formatted message with version, mode, and timestamp
- `FeedbackRequest` Pydantic model

## [1.10.0] — 2026-05-20
### Added
- Help page (sidebar, pinned below a divider) with three sections: System Diagnostics, FAQ & Troubleshooting, Report a Bug / Feature Request
- `/api/diag` endpoint — fast read-only health check (scheduler heartbeat age, IB Gateway TCP reachability, last CSP run, last wheel check, market status today, version); no IBKR API calls
- `_next_execution()` in `api.py` now accounts for market holidays — status bar shows Tuesday when Monday is a holiday

## [1.9.0] — 2026-05-20
### Added
- `market_calendar.py` — NYSE holiday calendar computed dynamically from rules (no external dependencies); covers all 10 federal/NYSE holidays including Saturday/Sunday observation shifts
- Scheduler now skips all Monday trading jobs (wheel check, CSP pipeline, Discord preview) on market holidays and automatically shifts execution to Tuesday — handles Memorial Day, Labor Day, MLK Day, Presidents' Day, etc.
- Friday assignment detection skips on Good Friday; daily risk monitor skips on any market holiday (e.g. Thanksgiving Thursday)
- Startup log updated to reflect Mon/Tue firing window with holiday-shift note

## [1.6.0] — 2026-05-17
### Added
- Wheel holdings with active stock positions now appear as covered call (CC) entries in the weekly plan — screener switches from CSP to CC for held tickers, using `call_20d_strike` / `call_20d_premium` from the Render API
- Render API (`/api/targets/csp`) now returns `call_20d_strike`, `call_20d_premium`, `call_20d_premium_pct`, `call_20d_delta`, `call_20d_iv` for every ticker (data was in `iv_summary` but not selected)
- `get_top_targets()` accepts `always_include` set — held tickers are guaranteed in the screener results even if they score below the top-N cutoff
- This Week page shows INTC-style CC rows with $0 capital, contracts fixed by shares held, and CC strike/premium
### Fixed
- Weekly plan position sizer now sizes the top (remainder) position first, iterating past ineligible tickers like SNDK (too expensive per contract), so the best viable target (e.g. BE) gets the max allocation instead of a normal-sized slot
- CC positions no longer consume CSP slot count — `num_positions` for CSP sizing is no longer reduced by active wheel holding count; budget deduction already handles the capital constraint
- `discord_poster.py` webhook URLs now read via `secrets_client.get_secret()` instead of `/run/secrets/` file mounts, which no longer exist after the compose cleanup in v1.5.0
- `docker-compose.yml` file-based Docker secret declarations removed — all secrets served by the `yrvi-secrets` HTTP service; eliminates bind-mount errors on hosts without local secret files
- `held_map` definition moved before `get_top_targets()` call in `api.py` (was referenced before assignment, causing `NameError` on This Week screener runs)
- Stale `targets` variable reference in `api.py` screener return renamed to `all_targets`

## [1.5.0] — 2026-05-15
### Added
- feat: enrich IBKR Holdings table with execution metadata (delta, buffer %, premium/contract, total premium)
- feat: capture trade_log.json at fill time for CSPs and CCs
- feat: backfill current positions from state.json where recoverable
- feat: /api/positions enriched with trade_log join

## [1.4.5] — 2026-05-11
### Added
- Shutdown button on Settings page with confirmation dialog
- `POST /api/shutdown` stops all YRVI containers (scheduler, web, ib_gateway, secrets, api last)
### Fixed
- Restart Scheduler now works in Docker mode (docker.sock mount)
- `POST /api/restart-scheduler` no longer returns HTTP 501 — runs `docker restart yrvi-scheduler-1`
### Changed
- `Dockerfile.api` installs static Docker CLI from download.docker.com (arch-aware, ~70MB)
- `docker-compose.yml` api service mounts `/var/run/docker.sock:ro` (note: read-only flag doesn't restrict Docker API commands)

## [1.4.4] — 2026-05-11
### Added
- Timezone dropdown on Settings page (6 US timezones)
- POST /api/settings/timezone validates the IANA name and persists to settings.json
- Scheduler reads timezone from settings.json at startup (falls back to TIME_ZONE env, then America/Los_Angeles)
- Closes #3

## [1.4.3] — 2026-05-11
### Changed
- tws_password_live moved to optional — paper-only members no longer blocked at setup

## [1.4.2] — 2026-05-11
### Fixed
- Secrets page now dynamically renders all secrets from API (was hardcoded to 5, now shows all 10)
- New Account Info section showing IBKR account ID and username fields

## [1.4.1] — 2026-05-11
### Fixed
- IB Gateway: stop retrying login on failure to prevent IBKR account lockout (`LoginFailed=terminate` patched into IBC config at startup, searches common paths and logs which one was patched)
- IB Gateway: credential preflight check before IBC starts — exits cleanly with a Discord alert if `tws_userid_*` or `tws_password_*` is missing from the secrets container
- IB Gateway: lockout dialog detection — case-insensitive match on "locked out", "excessive number of failed login attempts", "PASSWORD NOTICE", "Login failed"; sends Discord alert and halts container on any match
- IB Gateway entrypoint wraps the gateway in a monitored runner (instead of `exec`) so log lines can be observed; the gateway's own exit code is still propagated
- Note: docker-compose.yml `restart: "no"` (set in v1.3.x) retained — most defensive against lockout

## [1.4.0] — 2026-05-11
### Added
- Account credentials managed via secrets container UI at `http://localhost:8001` — IBKR account ID, IBKR username, and VNC password no longer require `.env.compose` edits
- New secret keys: `account_paper`, `tws_userid_paper` (required); `account_live`, `tws_userid_live`, `vnc_server_password` (optional)
- `setup.html`: new "Account Info" section above the existing passwords section, with helpful labels and hint text for each field
- `setup_docker.sh` CLI fallback now prompts for the 5 new secrets when the browser flow times out
- IB Gateway `entrypoint.sh` fetches `TWS_USERID`, `TWS_PASSWORD`, and `VNC_SERVER_PASSWORD` from the secrets container at startup; VNC falls back to `ibgateway123!test` when unset
### Changed
- `config.py`: `ACCOUNT` is now resolved via `secrets_client.get_secret` keyed by `TRADING_MODE` (paper vs live), with `ACCOUNT` env var as a fallback
- `api.py` `_live_ready()` checks live credentials via secrets container instead of env vars
- `docker-compose.yml`: removed the `:?` hard-fail injections for `ACCOUNT_PAPER` / `TWS_USERID_PAPER` and the `ACCOUNT_LIVE` / `IBKR_USERNAME_LIVE` env passthroughs for api/scheduler
- `docker/preflight.sh`: validates required secrets via the secrets-container `/secrets/status` endpoint and cross-checks that `account_paper` ≠ `tws_userid_paper`
### Removed
- `.env.compose` no longer carries `ACCOUNT_PAPER`, `TWS_USERID_PAPER`, `ACCOUNT_LIVE`, `TWS_USERID_LIVE`, `VNC_SERVER_PASSWORD`, `IBKR_USERNAME_LIVE`, `IBKR_PASSWORD_LIVE_FILE`
- Closes #1

## [1.3.1] — 2026-05-06
### Fixed
- README fully updated for v1.3.0 secrets container architecture
- Removed all stale macOS Keychain references from setup, security, and script-flow sections (11 references updated)
- docker/preflight.sh orphan secrets_dir variable removed

## [1.3.0] — 2026-05-06
### Added
- secrets container: AES-256-GCM encrypted secrets store (docker/secrets_service/)
- secrets_client.py: 3-tier secret resolution (secrets container → /run/secrets/ file → env var)
- SecretsPage in dashboard: manage all credentials via UI with status indicators and inline editing
- setup_docker.sh: browser-first secrets entry with CLI fallback, removes macOS Keychain dependency
- yrvi-restart.sh: verifies secrets container instead of re-injecting from Keychain
### Changed
- docker-compose.yml: added secrets service, updated depends_on for api/scheduler/ib_gateway
- api.py: /api/secrets/* proxy endpoints, secrets read via secrets_client
- scheduler.py: discord webhook read via secrets_client
### Removed
- macOS Keychain dependency — stack now works on Mac, Windows, and Linux
- --keep-secrets flag from setup_docker.sh and yrvi-restart.sh
- Plaintext secret file injection on restart

## [1.2.6] - May 2026
### Added
- Discord weekly results: footnotes explaining skip reasons appear at the bottom of the trades field when applicable — "Spread too wide" (liquidity check) and "Contract too large" ($70K max per position) only included if that skip occurred that week
- `trader.py` now records `skipped_contract_size` in execution results when a fallback candidate's single contract would exceed the $70,000 max position size
### Fixed
- "Failed Market Data" badge on This Week page — verified already resolved; `ThisWeek.jsx` was rewritten to a table/screener view and no longer makes live IBKR market data requests

## [1.2.5] - May 2026
### Added
- Performance page: "Total Realized" stat card showing combined option premium + forced-sale P&L
- Performance table: separate "Premium" and "Sales P&L" columns; footer shows net effect of forced sales
- Bar chart tooltip shows sales P&L alongside premium when a forced liquidation occurred that week
### Changed
- `ytd_tracker.json` now stores `premium_collected`, `shares_sold_pnl`, and `total_realized` per week (backwards-compatible: old entries with `realized` are normalized on read)
- YTD `total_premium`, weekly `yield_pct`, and annual goal progress track option premium only — forced liquidations no longer inflate these numbers
- Sidebar version label removed — status bar version pill is the single source of truth
### Fixed
- `yrvi-build.sh`: re-queries container ID after `docker compose up --build` so health polling in Step 4 inspects the live container instead of the pre-rebuild (stale) ID

## [1.2.1] - May 2026
### Added
- Discord `🚨🚨🚨 EMERGENCY SHARE SALE` alert fires immediately on every wheel share sale (dropped screener, earnings this week, no viable CC), with ticker, shares, fill price, proceeds, reason, and realized P&L
- `_find_cc_strike()` fetches live IBKR market price before building the strike candidate list; scan floor = max(assigned_strike, current_price × 0.95) to avoid scanning deep-ITM calls when a stock has run up
- `detect_assignments()` falls back to IBKR `avgCost` when `assigned_strike` is missing from state, eliminating 0.00 placeholders
- Same avgCost fallback applied in `run_wheel_check()` Step 0 for untracked stocks detected at Monday open

## [1.2.0] - May 2026
### Added
- scripts/yrvi-restart.sh: re-injects Keychain secrets before docker restart, fixing individual container restarts
- Watchdog auto-restarts ib_gateway after 30 min down outside market hours (never during 9:30–4:00 PM ET)
- auto_restart_gateway setting with dashboard toggle (default true)
### Changed
- Watchdog alerts distinguish auto-restart attempted vs manual intervention required
### Notes
- Drops beta label — first full stable release with live trading resilience features

## [0.1.0-beta] - April 2026
### Added
- Complete wheel strategy automation
- IBC auto-login
- React dashboard with dark/light mode
- Discord integration
- Live IBKR portfolio view
- Settings management
- Paper/Live trading toggle

## [1.1.0-beta] - April 2026
### Added
- macOS Keychain secrets management (replaces manual docker/secrets/ file creation)
- setup_docker.sh --paper / --live mode flags (required, replaces bare invocation)
- Password double-entry confirmation with character count on first run
- Ephemeral secret files — written at launch, deleted after containers start
- Secret rotation via Keychain Access.app (delete entry, re-run script)
- README: Hardware Requirements table, Security section, You Rock Club onboarding note
### Changed
- Steps 5 & 6 idempotent — login item and Desktop app skip if already installed
- Hardware tier policy: Mac Mini required for live trading, Windows scoped to paper only
- Versioning policy documented in README Version History

## [1.0.0-beta] - April 2026
### Added
- Docker containerization (replaces launchd)
- Cross-platform: Mac Intel/ARM + Windows
- Secrets management via macOS Keychain (ephemeral docker/secrets/ files)
- Auto-start via Docker login plist
- nginx serving React dashboard
- Socket-based health checks
- Scheduler heartbeat monitoring
### Changed
- setup_docker.sh replaces setup_ibc.sh
- startup.sh now checks Docker containers
