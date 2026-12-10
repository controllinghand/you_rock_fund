// The plain-English Dashboard: what you started with, what it's worth now, how
// it moved over any period (Yahoo-style), and what this week's premium means.
// Every number here can be checked by hand from the others on the page — the
// operator's view (margin, deployment by slot, IBKR holdings) lives on the
// Fund Tracking tab.
import { useEffect, useState, useCallback, useMemo } from 'react'
import { Link } from 'react-router-dom'
import axios from 'axios'
import { AreaChart, Area, XAxis, YAxis, Tooltip, ReferenceLine, ResponsiveContainer } from 'recharts'
import { AlertTriangle, ChevronRight, Clock, Info } from 'lucide-react'
import { useThemeContext } from '../ThemeProvider.jsx'
import { useCountdown, RunProgress } from './FundTracking.jsx'

const PERIODS = ['1D', '5D', '1M', '6M', 'YTD', '1Y', '5Y', 'All']
// The chart's period choice, remembered per device (private mode / blocked
// storage just falls back to 1M).
const PERIOD_KEY = 'yrvi.dashboard.period'
function savedPeriod() {
  try { const p = localStorage.getItem(PERIOD_KEY); return PERIODS.includes(p) ? p : '1M' }
  catch { return '1M' }
}
const PERIOD_LABEL = {
  '1D': 'Today', '5D': 'Past 5 days', '1M': 'Past month', '6M': 'Past 6 months',
  YTD: 'Year to date', '1Y': 'Past year', '5Y': 'Past 5 years', All: 'Since you started',
}
const GREEN = '#22c55e'
const RED   = '#ef4444'
const DAY   = 86400000

// ── formatting ────────────────────────────────────────────────
const usd = (n, cents = false) => n == null ? '—'
  : `$${Math.abs(n).toLocaleString(undefined, { minimumFractionDigits: cents ? 2 : 0, maximumFractionDigits: cents ? 2 : 0 })}`
const signed = (n, cents = false) => n == null ? '—' : `${n >= 0 ? '+' : '−'}${usd(n, cents)}`
const pct = (n, digits = 2) => n == null || !isFinite(n) ? '—' : `${n >= 0 ? '+' : '−'}${Math.abs(n).toFixed(digits)}%`
const tone = n => n == null ? 'text-gray-500' : n >= 0 ? 'text-green-500' : 'text-red-500'

// YYYY-MM-DD for a moment, in New York (the market's calendar, not the viewer's).
const etDate = ms => new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York' }).format(new Date(ms))
// A YYYY-MM-DD day as the 4 PM ET close (approx: 21:00 UTC).
const dayMs = d => Date.parse(`${d}T21:00:00Z`)
const fmtDay = (ms, withYear = true) => new Date(ms).toLocaleDateString('en-US',
  { month: 'short', day: 'numeric', ...(withYear ? { year: 'numeric' } : {}), timeZone: 'America/New_York' })
const fmtTime = ms => new Date(ms).toLocaleTimeString('en-US',
  { hour: 'numeric', minute: '2-digit', timeZone: 'America/New_York' }) + ' ET'

function periodStart(period, nowMs) {
  const d = new Date(nowMs)
  const back = (months) => { const x = new Date(d); x.setMonth(x.getMonth() - months); return x.getTime() }
  switch (period) {
    case '1M':  return back(1)
    case '6M':  return back(6)
    case '1Y':  return back(12)
    case '5Y':  return back(60)
    case 'YTD': return Date.parse(`${d.getFullYear()}-01-01T00:00:00`)
    default:    return null
  }
}

// Build the points and the baseline ("where this period started") for a period.
// Returns { points: [{t, v}], base, partialSince } — partialSince is set when the
// recorded history doesn't reach back to the period's start, so the page can say
// so instead of passing a shorter window off as the full one.
function buildSeries(period, hist, live, nowMs) {
  const daily    = (hist?.daily ?? []).map(([d, v]) => ({ d, t: dayMs(d), v }))
  const intraday = (hist?.intraday ?? []).map(([s, v]) => ({ t: s * 1000, v, d: etDate(s * 1000) }))
  const today    = etDate(nowMs)
  const past     = daily.filter(p => p.d < today)
  const lastVal  = live ?? daily.at(-1)?.v ?? null
  const nowPt    = lastVal != null ? [{ t: nowMs, v: lastVal }] : []
  const capital  = hist?.capital
  const incMs    = hist?.inception_date ? Date.parse(`${hist.inception_date}T13:30:00Z`) : null

  if (period === '1D' || period === '5D') {
    const days  = [...new Set(intraday.map(p => p.d))].sort()
    const keep  = new Set(period === '1D' ? [today] : days.slice(-5))
    let pts     = intraday.filter(p => keep.has(p.d))
    const first = pts[0]?.d ?? today
    const prior = past.filter(p => p.d < first).at(-1)
    pts = [...pts, ...nowPt]
    // Before any intraday reading (pre-market, or a fresh install) fall back to
    // "last close → now" so the headline still has a meaning.
    if (pts.length < 2 && prior) pts = [{ t: prior.t, v: prior.v }, ...nowPt]
    const base = prior?.v ?? pts[0]?.v ?? null
    const partialSince = period === '5D' && !prior && pts.length ? pts[0].t : null
    return { points: pts, base, partialSince }
  }

  if (period === 'All') {
    const start = capital && incMs ? [{ t: incMs, v: capital }] : []
    const pts = [...start, ...past, ...nowPt]
    return { points: pts, base: start[0]?.v ?? pts[0]?.v ?? null, partialSince: null, gapAfterStart: start.length && past.length === 0 }
  }

  const startMs = periodStart(period, nowMs)
  const before  = past.filter(p => p.t < startMs).at(-1)
  let pts = past.filter(p => p.t >= startMs)
  let base, partialSince = null
  if (before) {
    pts = [{ t: before.t, v: before.v }, ...pts]
    base = before.v
  } else if (capital && incMs && incMs >= startMs) {
    // The fund started inside this window: measure from the starting capital.
    pts = [{ t: incMs, v: capital }, ...pts]
    base = capital
  } else {
    base = pts[0]?.v ?? lastVal
    partialSince = pts[0]?.t ?? nowMs
  }
  return { points: [...pts, ...nowPt], base, partialSince }
}

function tickFormatter(spanMs) {
  if (spanMs < 2 * DAY)   return t => new Date(t).toLocaleTimeString('en-US', { hour: 'numeric', timeZone: 'America/New_York' })
  if (spanMs < 8 * DAY)   return t => new Date(t).toLocaleDateString('en-US', { weekday: 'short', timeZone: 'America/New_York' })
  if (spanMs < 70 * DAY)  return t => new Date(t).toLocaleDateString('en-US', { month: 'short', day: '2-digit', timeZone: 'America/New_York' })
  if (spanMs < 730 * DAY) return t => new Date(t).toLocaleDateString('en-US', { month: 'short', timeZone: 'America/New_York' })
  return t => new Date(t).toLocaleDateString('en-US', { year: 'numeric', timeZone: 'America/New_York' })
}

// The grey pill on the dashed "where the period started" line, like Yahoo's.
function BaseLabel({ viewBox, value, isDark }) {
  if (!viewBox) return null
  const text = usd(value)
  const w = text.length * 7.2 + 16
  return (
    <g>
      <rect x={viewBox.x + 6} y={viewBox.y - 11} width={w} height={22} rx={11}
        fill={isDark ? '#4b5563' : '#e5e7eb'} />
      <text x={viewBox.x + 6 + w / 2} y={viewBox.y + 4} textAnchor="middle" fontSize={12}
        fill={isDark ? '#f9fafb' : '#111827'} fontFamily="ui-monospace, monospace">{text}</text>
    </g>
  )
}

function ValueChart({ points: raw, base, isDark, onHover, compress }) {
  if (raw.length < 2 || base == null) {
    return (
      <div className="h-56 flex items-center justify-center text-sm text-gray-500 text-center px-6">
        Not enough history for this view yet — the app records your account value every
        trading day, so it fills in on its own.
      </div>
    )
  }
  // 1D/5D: space points evenly (by index) so nights and weekends don't draw as
  // long flat stretches — Yahoo squeezes the closed market out the same way.
  const points = raw.map((p, i) => ({ ...p, i }))
  const vals = points.map(p => p.v)
  const hi = Math.max(...vals, base)
  const lo = Math.min(...vals, base)
  // Split the line's colour at the baseline: green above where the period
  // started, red below. 0 = top of the chart, 1 = bottom.
  const off = hi === lo ? 0.5 : Math.min(1, Math.max(0, (hi - base) / (hi - lo)))
  const span = points.at(-1).t - points[0].t
  const pad = (hi - lo) * 0.08 || hi * 0.01

  return (
    <div className="relative">
      <ResponsiveContainer width="100%" height={230}>
        <AreaChart data={points} margin={{ top: 10, right: 70, left: 0, bottom: 0 }}
          onMouseMove={s => onHover(s?.activePayload?.[0]?.payload ?? null)}
          onMouseLeave={() => onHover(null)}>
          <defs>
            <linearGradient id="yrviStroke" x1="0" y1="0" x2="0" y2="1">
              <stop offset={0} stopColor={GREEN} /><stop offset={off} stopColor={GREEN} />
              <stop offset={off} stopColor={RED} /><stop offset={1} stopColor={RED} />
            </linearGradient>
            <linearGradient id="yrviFill" x1="0" y1="0" x2="0" y2="1">
              <stop offset={0} stopColor={GREEN} stopOpacity={0.18} />
              <stop offset={off} stopColor={GREEN} stopOpacity={0.03} />
              <stop offset={off} stopColor={RED} stopOpacity={0.03} />
              <stop offset={1} stopColor={RED} stopOpacity={0.18} />
            </linearGradient>
          </defs>
          <XAxis dataKey={compress ? 'i' : 't'} type="number" scale={compress ? 'linear' : 'time'}
            domain={['dataMin', 'dataMax']}
            tickFormatter={compress ? (i => tickFormatter(span)(points[Math.round(i)]?.t ?? 0)) : tickFormatter(span)} tick={{ fill: isDark ? '#9ca3af' : '#6b7280', fontSize: 12 }}
            axisLine={false} tickLine={false} minTickGap={40} />
          <YAxis hide domain={[lo - pad, hi + pad]} />
          <Tooltip content={() => null} cursor={{ stroke: isDark ? '#6b7280' : '#9ca3af', strokeWidth: 1 }} />
          <ReferenceLine y={base} stroke={isDark ? '#9ca3af' : '#6b7280'} strokeDasharray="4 4"
            label={<BaseLabel value={base} isDark={isDark} />} />
          <Area type="linear" dataKey="v" baseValue={base} stroke="url(#yrviStroke)" strokeWidth={2}
            fill="url(#yrviFill)" isAnimationActive={false} dot={false}
            activeDot={{ r: 4, fill: isDark ? '#fff' : '#111827' }} />
        </AreaChart>
      </ResponsiveContainer>
      {/* Period high / low on the right edge, like Yahoo. */}
      <div className="pointer-events-none absolute right-0 top-1 text-xs font-mono text-gray-500">{usd(hi)}</div>
      <div className="pointer-events-none absolute right-0 bottom-7 text-xs font-mono text-gray-500">{usd(lo)}</div>
    </div>
  )
}

function Row({ label, value, sub, strong, valueClass = '' }) {
  return (
    <div className={`flex items-baseline justify-between gap-4 py-2.5 ${strong ? 'border-t-2 border-gray-300 dark:border-gray-700 mt-1' : 'border-b border-gray-100 dark:border-gray-800'}`}>
      <div className="min-w-0">
        <div className={`${strong ? 'font-semibold text-gray-900 dark:text-white' : 'text-gray-700 dark:text-gray-300'} text-sm`}>{label}</div>
        {sub && <div className="text-xs text-gray-500 mt-0.5">{sub}</div>}
      </div>
      <div className={`font-mono shrink-0 ${strong ? 'text-lg font-bold' : 'text-base font-semibold'} ${valueClass}`}>{value}</div>
    </div>
  )
}

const card = 'bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 rounded-2xl'

export default function Dashboard() {
  const { isDark } = useThemeContext()
  const [hist, setHist]       = useState(null)
  const [positions, setPos]   = useState(null)
  const [perf, setPerf]       = useState(null)
  const [status, setStatus]   = useState(null)
  const [runStatus, setRun]   = useState(null)
  const [loading, setLoading] = useState(true)
  const [period, setPeriod]   = useState(savedPeriod)
  const [hover, setHover]     = useState(null)
  const [basis, setBasis]     = useState('week')   // 'week' | 'avg' for the projection

  const fetchAll = useCallback(async () => {
    try {
      // /api/positions first: it warms the IBKR snapshot the others read.
      const pos = await axios.get('/api/positions')
      const [h, p, s] = await Promise.all([
        axios.get('/api/account-history'), axios.get('/api/performance'), axios.get('/api/status'),
      ])
      setPos(pos.data); setHist(h.data); setPerf(p.data); setStatus(s.data)
    } catch (e) {
      console.error('[Dashboard] fetch error:', e)
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    fetchAll()
    const t = setInterval(fetchAll, 30000)
    return () => clearInterval(t)
  }, [fetchAll])

  useEffect(() => {
    let was = false
    const poll = async () => {
      try {
        const { data } = await axios.get('/api/run-status')
        if (was && !data.executing) fetchAll()
        was = !!data.executing
        setRun(data)
      } catch { /* best-effort */ }
    }
    poll()
    const t = setInterval(poll, 5000)
    return () => clearInterval(t)
  }, [fetchAll])

  const countdown = useCountdown(status?.next_execution)
  const netLiq  = hist?.net_liq ?? positions?.account_summary?.net_liquidation ?? null
  const nowMs   = Date.now()
  const series  = useMemo(() => buildSeries(period, hist, netLiq, nowMs),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [period, hist, netLiq])

  if (loading) {
    return <div className="flex items-center justify-center h-64">
      <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-blue-500" /></div>
  }

  // ── headline: the period's change, or the hovered point's ──────────
  const shown     = hover ?? series.points.at(-1) ?? null
  const shownVal  = shown?.v ?? netLiq
  const chg       = shownVal != null && series.base != null ? shownVal - series.base : null
  const chgPct    = chg != null && series.base ? (chg / series.base) * 100 : null
  const first     = series.points[0]
  const rangeText = hover
    ? (period === '1D' || period === '5D' ? `${fmtDay(hover.t, false)}, ${fmtTime(hover.t)}` : fmtDay(hover.t))
    : first ? `${fmtDay(first.t, period === 'All' || period === '5Y' || period === '1Y')} – ${fmtDay(nowMs)}` : ''

  // ── totals ───────────────────────────────────────────────────────────
  const capital   = hist?.capital ?? perf?.capital ?? 0
  const weeks     = perf?.weeks ?? []
  const premium   = perf?.total_premium ?? 0
  const stockPnl  = weeks.reduce((s, w) => s + (w.shares_sold_pnl ?? 0) + (w.called_away_pnl ?? 0), 0)
  const totalGain = netLiq != null ? netLiq - capital : null
  const totalPct  = totalGain != null && capital ? (totalGain / capital) * 100 : null
  const other     = totalGain != null ? totalGain - premium - stockPnl : null
  const daily     = hist?.daily ?? []
  const todayKey  = etDate(nowMs)
  const prevClose = [...daily].reverse().find(([d]) => d < todayKey)?.[1] ?? null
  const dayGain   = netLiq != null && prevClose != null ? netLiq - prevClose : null
  const sinceText = hist?.inception_date ? fmtDay(Date.parse(`${hist.inception_date}T17:00:00Z`)) : null

  // ── this week + 52-week projection ───────────────────────────────────
  const wk        = positions?.weekly_pnl ?? {}
  const weekPrem  = (wk.csp_premium ?? 0) + (wk.cc_premium ?? 0)
  const avgPrem   = perf?.weeks_traded ? premium / perf.weeks_traded : 0
  const usePrem   = basis === 'week' ? weekPrem : avgPrem
  const rate      = netLiq ? usePrem / netLiq : 0
  const yearSimple    = usePrem * 52
  const yearCompound  = netLiq ? netLiq * (Math.pow(1 + rate, 52) - 1) : 0
  const weekOf    = wk.week_start ? fmtDay(Date.parse(`${wk.week_start}T17:00:00Z`), false) : null

  return (
    <div className="space-y-5 max-w-4xl mx-auto">
      {status?.dry_run && (
        <div className="flex items-start gap-3 bg-yellow-100 dark:bg-yellow-900/40 border border-yellow-300 dark:border-yellow-800 text-yellow-800 dark:text-yellow-300 rounded-xl p-4 text-sm">
          <AlertTriangle size={20} className="shrink-0 mt-0.5" />
          <div><span className="font-semibold">Practice mode is on</span> — the app is only simulating
            trades, nothing real is being bought or sold. Turn it off in{' '}
            <Link to="/settings" className="font-semibold underline">Settings → Dry Run</Link>.</div>
        </div>
      )}

      {/* Next run — one quiet line, or the live progress card while it runs */}
      {runStatus?.executing ? <RunProgress runStatus={runStatus} /> : (
        <div className="flex items-center gap-2 text-sm text-gray-500">
          <Clock size={15} />
          <span>Next trades in <span className="font-mono font-semibold text-gray-900 dark:text-white">{countdown || '—'}</span></span>
          {status?.track && (
            <span className="ml-auto text-xs font-bold px-2.5 py-0.5 rounded-full bg-purple-100 text-purple-700 dark:bg-purple-900/40 dark:text-purple-300"
              title={`Strategy: ${status.track.name}`}>{status.track.emoji} {status.track.id}</span>
          )}
        </div>
      )}

      {/* ── Account value, Yahoo-style ─────────────────────────────── */}
      <div className={`${card} p-5 sm:p-6`}>
        <div className="text-sm text-gray-500 mb-1">Your account is worth</div>
        <div className="flex items-baseline flex-wrap gap-x-3 gap-y-1">
          <div className="text-4xl sm:text-5xl font-bold tracking-tight text-gray-900 dark:text-white font-mono">
            {usd(shownVal, true)}
          </div>
          <div className={`text-xl sm:text-2xl font-semibold font-mono ${tone(chg)}`}>
            {signed(chg, true)} ({pct(chgPct)})
          </div>
        </div>
        <div className="mt-1">
          <span className="font-semibold text-gray-900 dark:text-white">{hover ? 'Change from start of period' : PERIOD_LABEL[period]}</span>
          <span className="text-gray-500 text-sm ml-2">{rangeText}</span>
        </div>

        <div className="mt-4 -mx-2">
          <ValueChart points={series.points} base={series.base} isDark={isDark} onHover={setHover}
            compress={period === '1D' || period === '5D'} />
        </div>

        <div className="flex flex-wrap gap-1 mt-2">
          {PERIODS.map(p => (
            <button key={p} onClick={() => { setPeriod(p); setHover(null); try { localStorage.setItem(PERIOD_KEY, p) } catch {} }}
              className={`px-3.5 py-1.5 rounded-lg text-sm font-semibold transition-colors ${
                p === period ? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900'
                  : 'text-gray-600 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800'}`}>{p}</button>
          ))}
        </div>
        {series.partialSince && (
          <div className="mt-3 flex items-start gap-1.5 text-xs text-gray-500">
            <Info size={13} className="shrink-0 mt-0.5" />
            Daily tracking began {fmtDay(series.partialSince)}, so this view starts there. It fills in by itself as the days go by.
          </div>
        )}
        {(series.partialSince || (period === 'All' && series.gapAfterStart)) && (() => {
          const st = hist?.backfill?.result?.status
          if (st === 'not_configured') return (
            <div className="mt-1.5 ml-5 text-xs text-gray-500">
              IBKR can fill in the past year:{' '}
              <Link to="/secrets" className="underline text-blue-600 dark:text-blue-400">add an IBKR Flex NAV Query ID</Link>.
            </div>)
          if (st === 'error' || st === 'no_nav_rows' || st === 'no_nav_dates') return (
            <div className="mt-1.5 ml-5 text-xs text-amber-600 dark:text-amber-400">
              Couldn't fill in past days from IBKR: {hist.backfill.result.detail}
            </div>)
          return null
        })()}
        {period === 'All' && series.gapAfterStart && (
          <div className="mt-3 flex items-start gap-1.5 text-xs text-gray-500">
            <Info size={13} className="shrink-0 mt-0.5" />
            Straight line from your starting balance — day-by-day values are recorded from now on.
          </div>
        )}
      </div>

      {/* ── My Fund: the two numbers everyone asks for ─────────────── */}
      <div className={`${card} p-5 sm:p-6`}>
        <div className="text-xs font-bold tracking-wider text-gray-500 uppercase mb-3">My Fund</div>
        <div className="flex justify-between items-baseline py-1.5">
          <div className="text-gray-700 dark:text-gray-300 whitespace-nowrap">Today's gain</div>
          <div className={`font-mono text-lg font-semibold ${tone(dayGain)}`}>
            {dayGain == null ? '—' : `${signed(dayGain, true)} (${pct(prevClose ? dayGain / prevClose * 100 : null)})`}
          </div>
        </div>
        <div className="flex justify-between items-baseline py-1.5">
          <div className="text-gray-700 dark:text-gray-300 whitespace-nowrap">Total gain</div>
          <div className={`font-mono text-lg font-semibold ${tone(totalGain)}`}>
            {signed(totalGain, true)} ({pct(totalPct)})
          </div>
        </div>
        <div className="grid grid-cols-3 gap-3 mt-4 pt-4 border-t border-gray-100 dark:border-gray-800">
          <div><div className="text-xs text-gray-500">Started with</div><div className="font-mono font-semibold text-gray-900 dark:text-white">{usd(capital)}</div></div>
          <div><div className="text-xs text-gray-500">Worth today</div><div className="font-mono font-semibold text-gray-900 dark:text-white">{usd(netLiq)}</div></div>
          <div><div className="text-xs text-gray-500">Running since</div><div className="font-semibold text-gray-900 dark:text-white">{sinceText ?? '—'}</div></div>
        </div>
      </div>

      {/* ── This week's premium, as one big % ──────────────────────── */}
      <div className={`${card} p-5 sm:p-6`}>
        <div className="flex items-center justify-between flex-wrap gap-2 mb-4">
          <div className="text-xs font-bold tracking-wider text-gray-500 uppercase">
            {basis === 'week' ? `This week${weekOf ? ` · week of ${weekOf}` : ''}` : `Your average week · ${perf?.weeks_traded ?? 0} weeks`}
          </div>
          <div className="flex text-xs rounded-lg border border-gray-200 dark:border-gray-700 overflow-hidden">
            {[['week', 'This week'], ['avg', 'Average week']].map(([k, l]) => (
              <button key={k} onClick={() => setBasis(k)}
                className={`px-3 py-1 font-medium ${basis === k ? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900' : 'text-gray-600 dark:text-gray-300'}`}>{l}</button>
            ))}
          </div>
        </div>

        <div className="grid sm:grid-cols-[1fr_auto] gap-5 items-center">
          <div className="space-y-1 text-sm">
            <div className="flex justify-between gap-4"><span className="text-gray-600 dark:text-gray-400">Premium collected</span><span className="font-mono font-semibold text-gray-900 dark:text-white">{usd(usePrem)}</span></div>
            <div className="flex justify-between gap-4"><span className="text-gray-600 dark:text-gray-400">÷ Your account</span><span className="font-mono font-semibold text-gray-900 dark:text-white">{usd(netLiq)}</span></div>
          </div>
          <div className="text-center sm:text-right">
            <div className="text-6xl font-extrabold tracking-tight text-green-500 font-mono">{(rate * 100).toFixed(2)}%</div>
            <div className="text-sm text-gray-500">{basis === 'week' ? 'earned this week' : 'earned in an average week'}</div>
          </div>
        </div>

        <div className="mt-5 pt-4 border-t border-gray-100 dark:border-gray-800">
          <div className="text-sm font-semibold text-gray-900 dark:text-white mb-2">If every week for a year (52 weeks) were like this:</div>
          <div className="grid sm:grid-cols-2 gap-3">
            <div className="rounded-xl bg-gray-50 dark:bg-gray-800/60 p-4">
              <div className="text-xs text-gray-500">Taking the premium out each week</div>
              <div className="font-mono text-2xl font-bold text-gray-900 dark:text-white mt-1">{usd(yearSimple)}</div>
              <div className="text-sm text-green-500 font-semibold">{(rate * 52 * 100).toFixed(1)}% a year</div>
              <div className="text-xs text-gray-500 mt-1 font-mono">{usd(usePrem)} × 52</div>
            </div>
            <div className="rounded-xl bg-gray-50 dark:bg-gray-800/60 p-4">
              <div className="text-xs text-gray-500">Reinvesting it (compounding)</div>
              <div className="font-mono text-2xl font-bold text-gray-900 dark:text-white mt-1">{usd(yearCompound)}</div>
              <div className="text-sm text-green-500 font-semibold">{((Math.pow(1 + rate, 52) - 1) * 100).toFixed(1)}% a year</div>
              <div className="text-xs text-gray-500 mt-1 font-mono">{(rate * 100).toFixed(2)}% a week, 52 times over</div>
            </div>
          </div>
          <div className="mt-3 text-xs text-gray-500 flex items-start gap-1.5">
            <Info size={13} className="shrink-0 mt-0.5" />
            <span>A what-if, not a promise. It counts premium only — if a stock we're assigned falls, that
              loss isn't in this number. Your real result so far is the <span className="font-semibold">Total gain</span> above.</span>
          </div>
        </div>
      </div>

      {/* ── How it adds up ─────────────────────────────────────────── */}
      <div className={`${card} p-5 sm:p-6`}>
        <div className="text-xs font-bold tracking-wider text-gray-500 uppercase mb-2">How it adds up</div>
        <Row label="Started with" sub={sinceText ? `Fund budget, ${sinceText}` : 'Fund budget'} value={usd(capital)} valueClass="text-gray-900 dark:text-white" />
        <Row label="+ Option premium collected" sub={`All ${perf?.weeks_traded ?? 0} weeks`} value={signed(premium)} valueClass={tone(premium)} />
        <Row label="+ Stock sold or called away" sub="Gains and losses on shares we owned and then sold" value={signed(stockPnl)} valueClass={tone(stockPnl)} />
        <Row label="+ Open positions, interest & fees"
          sub="What today's open trades are worth vs. when we opened them, plus interest and commissions. Moves daily; settles as trades close."
          value={signed(other)} valueClass={tone(other)} />
        <Row strong label="= Worth today" value={usd(netLiq)} valueClass="text-gray-900 dark:text-white" />
        <div className="mt-3 text-xs text-gray-500">
          "Started with" is the Fund Budget in Settings. If you deposited a different amount, set it there so this adds up.
        </div>
      </div>

      <Link to="/fund-tracking" className={`${card} p-4 flex items-center justify-between text-sm text-gray-700 dark:text-gray-300 hover:border-blue-400 transition-colors`}>
        <span>See every position, margin, and run details</span>
        <span className="flex items-center gap-1 text-blue-600 dark:text-blue-400 font-semibold">Fund Tracking <ChevronRight size={16} /></span>
      </Link>
    </div>
  )
}
