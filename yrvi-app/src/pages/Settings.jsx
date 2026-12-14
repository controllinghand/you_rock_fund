import { useEffect, useState, useCallback, useRef } from 'react'
import axios from 'axios'
import { Save, AlertTriangle, CheckCircle, Send, Sun, Moon, Monitor, RefreshCw, Power, RotateCcw, Upload, Download, RotateCw, ExternalLink, KeyRound, Pause, Play } from 'lucide-react'
import { useThemeContext } from '../ThemeProvider.jsx'
import { useUnsavedChanges } from '../components/UnsavedChanges.jsx'

// Earliest allowed execution is 07:00 PST. The wheel check runs 5 min before
// execution and must land after the 6:30 open (to price CCs) yet before the CSP
// pipeline. 7:00 → wheel check at 6:55 (~25 min post-open), safe on live AND on
// paper's 15-min-delayed feed. The scheduler enforces the same floor server-side.
const MIN_EXEC_TIME = '07:00'

const PRESET_TIMES = [
  { value: '07:00', et: '10:00 AM ET', note: '30 min after open — earliest' },
  { value: '07:30', et: '10:30 AM ET', note: '1 hr after open' },
  { value: '08:00', et: '11:00 AM ET', note: '' },
  { value: '09:00', et: '12:00 PM ET', note: 'Noon ET' },
  { value: '10:00', et: '1:00 PM ET',  note: 'Recommended ★' },
  { value: '11:00', et: '2:00 PM ET',  note: '' },
]

function fmtExecTime(val) {
  if (!val) return ''
  const [hStr, mStr] = val.split(':')
  const h = parseInt(hStr, 10)
  const m = parseInt(mStr, 10)
  if (isNaN(h) || isNaN(m)) return val
  const pad = n => String(n).padStart(2, '0')
  const pst12 = h % 12 || 12
  const pstAP  = h >= 12 ? 'PM' : 'AM'
  const etH    = (h + 3) % 24
  const et12   = etH % 12 || 12
  const etAP   = etH >= 12 ? 'PM' : 'AM'
  return `${pst12}:${pad(m)} ${pstAP} PST (${et12}:${pad(m)} ${etAP} ET)`
}

function isPreset(val) {
  return PRESET_TIMES.some(p => p.value === val)
}

// The wheel check — stop-loss sells + covered calls — fires 5 min BEFORE the
// execution time (scheduler.py `_offset_time(exec_h, exec_m, 5)`) so share sales
// free capital before the CSP sizer computes its budget. Mirrors the server-side
// 7:00 floor so the note never advertises a time the scheduler won't actually use.
function wheelCheckTime(val) {
  if (!/^\d{2}:\d{2}$/.test(val || '')) return ''
  const eff = val < MIN_EXEC_TIME ? MIN_EXEC_TIME : val
  const [h, m] = eff.split(':').map(n => parseInt(n, 10))
  if (isNaN(h) || isNaN(m)) return ''
  const mins = (h * 60 + m - 5 + 1440) % 1440
  const wh = Math.floor(mins / 60)
  const wm = mins % 60
  const h12 = wh % 12 || 12
  return `${h12}:${String(wm).padStart(2, '0')} ${wh >= 12 ? 'PM' : 'AM'} PST`
}

// Every half hour of the day, plus IBKR's 11:59 PM default. The list used to run
// 7 PM → 2 AM only, on the assumption that the gateway restart belongs overnight.
// That assumption cost a Monday run: the gateway wedges as its JVM ages, and with
// the restart pinned to the small hours the week's execution always landed on an
// 8-10 hour old gateway with no way to schedule a fresher one.
const RESTART_TIME_OPTIONS = (() => {
  const pad = n => String(n).padStart(2, '0')
  const opts = []
  for (let mins = 0; mins < 1440; mins += 30) {
    const h = Math.floor(mins / 60)
    const m = mins % 60
    opts.push(`${pad(h % 12 || 12)}:${pad(m)} ${h >= 12 ? 'PM' : 'AM'}`)
    if (h === 23 && m === 30) opts.push('11:59 PM')   // keep the default in order
  }
  return opts
})()

// "07:00 AM" → minutes past midnight, for the collision check below.
function restartTimeToMins(val) {
  const m = /^(\d{2}):(\d{2}) (AM|PM)$/.exec(val || '')
  if (!m) return null
  let h = parseInt(m[1], 10) % 12
  if (m[3] === 'PM') h += 12
  return h * 60 + parseInt(m[2], 10)
}

// A restart inside the execution window is the one genuinely damaging choice on
// this control: the gateway would be reconnecting exactly while the wheel check
// and CSP pipeline are placing orders. Warn from the wheel check (exec − 5 min)
// through an hour past execution, matching the api's own EXEC_WINDOW_AFTER_MIN.
function restartHitsExecWindow(restartVal, execVal) {
  const r = restartTimeToMins(restartVal)
  if (r === null || !/^\d{2}:\d{2}$/.test(execVal || '')) return false
  const [eh, em] = execVal.split(':').map(n => parseInt(n, 10))
  if (isNaN(eh) || isNaN(em)) return false
  const start = (eh * 60 + em - 5 + 1440) % 1440
  const end   = (eh * 60 + em + 60) % 1440
  return start <= end ? (r >= start && r <= end) : (r >= start || r <= end)
}

function SliderRow({ label, value, min, max, step = 1, format = v => v, onChange, description }) {
  const fillPct = max > min ? Math.min(100, Math.max(0, ((value - min) / (max - min)) * 100)) : 0
  return (
    <div>
      <div className="flex items-center gap-4">
        <div className="w-40 shrink-0">
          <div className="text-gray-700 dark:text-gray-300 text-sm">{label}</div>
          <div className="text-blue-500 dark:text-blue-400 font-medium text-sm">{format(value)}</div>
        </div>
        <input
          type="range"
          min={min}
          max={max}
          step={step}
          value={value}
          onChange={e => onChange(Number(e.target.value))}
          className="yrvi-range flex-1"
          style={{ '--fill': `${fillPct}%` }}
        />
        <div className="flex gap-1 text-xs text-gray-400 dark:text-gray-600 w-28 shrink-0 justify-end">
          <span>{format(min)}</span>
          <span>–</span>
          <span>{format(max)}</span>
        </div>
      </div>
      {description && (
        <div className="ml-40 mt-1 text-xs text-gray-500 dark:text-gray-600 leading-relaxed">
          {description}
        </div>
      )}
    </div>
  )
}

function Section({ title, emoji, children }) {
  return (
    <div className="bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-800 rounded-xl p-5 space-y-4">
      <div className="text-gray-900 dark:text-white font-semibold text-sm flex items-center gap-2">
        <span>{emoji}</span>
        {title}
      </div>
      {children}
    </div>
  )
}

function Toggle({ label, sub, checked, onChange }) {
  return (
    <label className="flex items-center justify-between cursor-pointer select-none">
      <div>
        <div className="text-gray-700 dark:text-gray-300 text-sm">{label}</div>
        {sub && <div className="text-gray-500 dark:text-gray-600 text-xs mt-0.5">{sub}</div>}
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        onClick={() => onChange(!checked)}
        className={`relative inline-flex h-5 w-9 shrink-0 ml-3 items-center rounded-full transition-colors ${
          checked ? 'bg-blue-600' : 'bg-gray-200 dark:bg-gray-700'
        }`}
      >
        <span className={`inline-block h-3.5 w-3.5 transform rounded-full bg-white transition-transform ${
          checked ? 'translate-x-4' : 'translate-x-1'
        }`} />
      </button>
    </label>
  )
}

function TickerExcludeInput({ value, onChange }) {
  const [draft, setDraft] = useState('')
  const tickers = Array.isArray(value) ? value : []

  const add = () => {
    const sym = draft.trim().toUpperCase()
    if (sym && !tickers.includes(sym)) onChange([...tickers, sym].sort())
    setDraft('')
  }
  const remove = (sym) => onChange(tickers.filter(t => t !== sym))

  return (
    <div>
      <div className="text-gray-700 dark:text-gray-300 text-sm">Excluded Tickers</div>
      <div className="text-gray-500 dark:text-gray-600 text-xs mt-0.5 mb-2">
        Never traded by the wheel — no CSPs, no covered calls, never sold. Use for long-term holds.
      </div>
      <div className="flex flex-wrap gap-2 mb-2">
        {tickers.length === 0 && (
          <span className="text-xs text-gray-400 dark:text-gray-600 italic">None excluded</span>
        )}
        {tickers.map(sym => (
          <span key={sym} className="inline-flex items-center gap-1 text-xs font-mono bg-gray-100 dark:bg-gray-800 text-gray-700 dark:text-gray-300 border border-gray-200 dark:border-gray-700 rounded-full px-2.5 py-1">
            {sym}
            <button type="button" onClick={() => remove(sym)} className="text-gray-400 hover:text-red-500" title={`Remove ${sym}`}>×</button>
          </span>
        ))}
      </div>
      <input
        type="text"
        value={draft}
        onChange={e => setDraft(e.target.value)}
        onKeyDown={e => { if (e.key === 'Enter' || e.key === ',') { e.preventDefault(); add() } }}
        onBlur={add}
        placeholder="Add ticker (e.g. AAPL) — Enter to add"
        className="w-full text-sm bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-700 rounded-lg px-3 py-2 text-gray-900 dark:text-white placeholder-gray-400 dark:placeholder-gray-600 focus:outline-none focus:border-blue-500"
      />
    </div>
  )
}

const THEME_OPTIONS = [
  { value: 'system', label: 'System', icon: Monitor },
  { value: 'light',  label: 'Light',  icon: Sun },
  { value: 'dark',   label: 'Dark',   icon: Moon },
]

const TIMEZONES = [
  { value: 'America/Los_Angeles', label: 'Pacific  — America/Los_Angeles' },
  { value: 'America/Denver',      label: 'Mountain — America/Denver' },
  { value: 'America/Chicago',     label: 'Central  — America/Chicago' },
  { value: 'America/New_York',    label: 'Eastern  — America/New_York' },
  { value: 'America/Anchorage',   label: 'Alaska   — America/Anchorage' },
  { value: 'Pacific/Honolulu',    label: 'Hawaii   — Pacific/Honolulu' },
]

export default function SettingsPage() {
  const [settings, setSettings]           = useState(null)
  const [original, setOriginal]           = useState(null)
  const [saving, setSaving]               = useState(false)
  const [testing, setTesting]             = useState(false)
  const [msg, setMsg]                     = useState(null)
  const [showModal, setShowModal]         = useState(false)
  const [confirm, setConfirm]             = useState('')
  const [switching, setSwitching]         = useState(false)
  const [liveReady, setLiveReady]         = useState(null)
  const [liveMissing, setLiveMissing]     = useState([])
  const [liveChecking, setLiveChecking]   = useState(false)
  const [accountMasked, setAccountMasked] = useState('')
  const [restarting, setRestarting]         = useState(false)
  const [restartResult, setRestartResult]   = useState(null)
  const [patching, setPatching]             = useState(false)
  const [patchResult, setPatchResult]       = useState(null)
  const [resettingGw, setResettingGw]       = useState(false)
  const [resetGwResult, setResetGwResult]   = useState(null)
  const [tokenStatus, setTokenStatus]       = useState(null)
  const [refreshingToken, setRefreshingToken] = useState(false)
  const [refreshTokenResult, setRefreshTokenResult] = useState(null)
  const [timezone, setTimezone]                 = useState('')
  const [timezoneOriginal, setTimezoneOriginal] = useState('')
  const [tzSaving, setTzSaving]                 = useState(false)
  // What the running scheduler is actually using. Tracked separately from
  // `original` (the saved-to-disk baseline) because persisting a new time does
  // NOT live-reschedule the scheduler — only a restart does. Gating the "restart
  // scheduler" prompt on these (not on the dirty/saved state) keeps the button
  // visible after a plain Save, until the scheduler has actually been restarted
  // onto the new value. Initialized at load assuming disk and scheduler agree.
  const [appliedExecTime, setAppliedExecTime]   = useState(null)
  const [appliedTimezone, setAppliedTimezone]   = useState('')
  const [confirmReset, setConfirmReset]           = useState(false)
  const [showShutdownModal, setShowShutdownModal] = useState(false)
  const [shuttingDown, setShuttingDown]           = useState(false)
  const [systemOffline, setSystemOffline]         = useState(false)
  // System Control — Pause/Resume trading (A) + Restart All (B)
  const [pausing, setPausing]                     = useState(false)
  const [pauseResult, setPauseResult]             = useState(null)
  const [showRestartAllModal, setShowRestartAllModal] = useState(false)
  const [restartingAll, setRestartingAll]         = useState(false)

  // Reconciler
  const [reconXml, setReconXml]               = useState('')
  const [reconDateFrom, setReconDateFrom]     = useState('')
  const [reconDateTo, setReconDateTo]         = useState('')
  const [reconPreview, setReconPreview]       = useState(null)
  const [reconRunning, setReconRunning]       = useState(false)
  const [reconCommitting, setReconCommitting] = useState(false)
  const [reconMsg, setReconMsg]               = useState(null)
  const [reconMode, setReconMode]             = useState('upload') // 'upload' | 'flex'
  const [ytdWeeks, setYtdWeeks]               = useState(null)
  const [manualWeekStart, setManualWeekStart] = useState('')
  const [manualPremium, setManualPremium]     = useState('')
  const [manualSaving, setManualSaving]       = useState(false)
  const [showManual, setShowManual]           = useState(false)
  const [confirmDelete, setConfirmDelete]     = useState(null) // week_start pending delete confirm
  const [deleting, setDeleting]               = useState(false)
  const fileInputRef                          = useRef(null)

  const [trackDefs, setTrackDefs] = useState([])

  const { theme, setTheme } = useThemeContext()
  const { setDirty } = useUnsavedChanges()

  useEffect(() => {
    axios.get('/api/tracks')
      .then(r => setTrackDefs(r.data?.tracks ?? []))
      .catch(() => setTrackDefs([]))   // selector hides; the toggles still work
  }, [])

  // YRVI-MT 🚢: this week's gates as the website froze them (display only).
  const [trendWeek, setTrendWeek] = useState(null)
  const mtOn = !!settings?.trend_filter_enabled && !settings?.csp_only_mode
  useEffect(() => {
    if (!mtOn) { setTrendWeek(null); return }
    axios.get('/api/trend', { timeout: 100000 })
      .then(r => setTrendWeek(r.data))
      .catch(() => setTrendWeek({ ok: false, status: 'unreachable', reasons: ['could not reach the website'] }))
  }, [mtOn])

  useEffect(() => {
    axios.get('/api/settings').then(r => {
      setSettings(r.data)
      setOriginal(r.data)
      setAppliedExecTime(r.data?.execution_time ?? '10:00')
      const tz = r.data?.timezone || 'America/Los_Angeles'
      setTimezone(tz)
      setTimezoneOriginal(tz)
      setAppliedTimezone(tz)
    })
  }, [])

  // Poll /api/status for the weekly IB Key token state (drives the status line
  // and the Refresh Weekly Token button). 20s cadence catches the post-2FA
  // transition without hammering the API.
  useEffect(() => {
    let alive = true
    const pull = () => axios.get('/api/status', { timeout: 4000 })
      .then(r => { if (alive) setTokenStatus(r.data) })
      .catch(() => {})
    pull()
    const id = setInterval(pull, 20000)
    return () => { alive = false; clearInterval(id) }
  }, [])

  // Once the token re-establishes, clear the "Gateway restarting — check your
  // phone" notice so it doesn't linger next to the now-active status.
  useEffect(() => {
    if (tokenStatus?.weekly_token_active) setRefreshTokenResult(null)
  }, [tokenStatus?.weekly_token_active])

  const set = useCallback((key, val) => {
    setSettings(prev => ({ ...prev, [key]: val }))
  }, [])

  // Selecting a track stages every setting it pins, in one update — the
  // toggles below visibly move, then Save writes them like any other edit.
  // There is no separate "track" field on disk: the track IS those settings.
  const applyTrack = useCallback((track) => {
    setSettings(prev => ({ ...prev, ...(track.pins ?? {}) }))
  }, [])

  // Mirror of tracks.py resolve_track(), run against the UNSAVED edits so the
  // selection previews before saving. The pin TABLE still comes from the
  // server (/api/tracks) — only the comparison lives here, so there is one
  // definition. StatusBar shows the server's own answer, which means any
  // divergence between these two matchers surfaces immediately as a mismatch
  // between this page and the badge rather than hiding.
  const resolveTrack = useCallback((cur) => {
    const matches = (key, want) => {
      if (!(key in (cur ?? {}))) return false      // absence is not a match
      const have = cur[key]
      if (typeof want === 'boolean') return !!have === want
      if (typeof want === 'number')  return Math.abs(Number(have) - want) < 1e-9
      return have === want
    }
    return trackDefs.find(t =>
      !t.coming_soon &&
      Object.keys(t.pins ?? {}).length > 0 &&
      Object.entries(t.pins).every(([k, v]) => matches(k, v))
    ) ?? trackDefs.find(t => t.id === 'YRVI-Custom') ?? null
  }, [trackDefs])

  const showMsg = (type, text) => {
    setMsg({ type, text })
    setTimeout(() => setMsg(null), 4000)
  }

  const save = async () => {
    setSaving(true)
    try {
      const res = await axios.post('/api/settings', settings)
      setSettings(res.data)
      setOriginal(res.data)
      showMsg('success', 'Settings saved')
    } catch (err) {
      showMsg('error', err.response?.data?.detail ?? err.message)
    } finally {
      setSaving(false)
    }
  }

  const testDiscord = async () => {
    setTesting(true)
    try {
      await axios.post('/api/discord-test')
      showMsg('success', 'Test notification sent to Discord')
    } catch (err) {
      showMsg('error', err.response?.data?.detail ?? err.message)
    } finally {
      setTesting(false)
    }
  }

  const confirmShutdown = async () => {
    setShuttingDown(true)
    setShowShutdownModal(false)
    try {
      await axios.post('/api/shutdown', { confirm: 'shutdown' })
    } catch (err) {
      // The api kills itself shortly after responding, so a network error here
      // means the shutdown is in progress — treat as success.
      const status = err?.response?.status
      if (status === 400 || status === 501) {
        showMsg('error', err.response?.data?.detail ?? 'Shutdown rejected')
        setShuttingDown(false)
        return
      }
    }
    // Poll until the API stops responding, then show the offline screen.
    const checkOffline = async () => {
      try {
        await axios.get('/api/status', { timeout: 2000 })
        setTimeout(checkOffline, 1500)
      } catch {
        setSystemOffline(true)
      }
    }
    setTimeout(checkOffline, 2000)
  }

  // Whether the operator has intentionally paused trading (System Control marker,
  // surfaced by /api/status). Drives the Pause ↔ Resume toggle. Distinct from a
  // real gateway outage — a genuine outage leaves trading_paused false so the
  // watchdog (not this button) handles recovery.
  const tradingPaused = tokenStatus?.trading_paused === true

  // Option A — pause / resume trading. api + web stay up, so this page never
  // goes offline; we just flip the button and surface the result inline.
  const toggleTrading = async () => {
    const resuming = tradingPaused
    setPausing(true)
    setPauseResult(null)
    try {
      const res = await axios.post(resuming ? '/api/trading/start' : '/api/trading/stop')
      setPauseResult({ ok: res.data.success, text: res.data.message })
      // Refresh status so the Pause ↔ Resume button flips immediately rather
      // than waiting for the 20s status poll.
      axios.get('/api/status', { timeout: 4000 }).then(r => setTokenStatus(r.data)).catch(() => {})
    } catch (err) {
      setPauseResult({ ok: false, text: err.response?.data?.detail ?? 'Action failed — check logs' })
    } finally {
      setPausing(false)
    }
  }

  // Option B — restart every container (clean reboot, no rebuild). api restarts
  // itself last, so we bounce to the offline overlay and poll until it's back.
  const confirmRestartAll = async () => {
    setRestartingAll(true)
    setShowRestartAllModal(false)
    try {
      await axios.post('/api/restart-all')
    } catch (err) {
      const status = err?.response?.status
      if (status === 501) {
        showMsg('error', err.response?.data?.detail ?? 'Restart rejected')
        setRestartingAll(false)
        return
      }
      // api killing itself mid-request looks like a network error — expected.
    }
    // Wait for the API to drop, then come back, then reload the app fresh.
    let sawDown = false
    const poll = async () => {
      try {
        await axios.get('/api/status', { timeout: 2000 })
        if (sawDown) { window.location.reload(); return }
        setTimeout(poll, 1500)
      } catch {
        sawDown = true
        setTimeout(poll, 1500)
      }
    }
    setTimeout(poll, 2500)
  }

  const saveTimezone = async () => {
    setTzSaving(true)
    try {
      const res = await axios.post('/api/settings/timezone', { timezone })
      setTimezone(res.data.timezone)
      setTimezoneOriginal(res.data.timezone)
      showMsg('success', 'Timezone saved — restart the scheduler for changes to take effect')
    } catch (err) {
      showMsg('error', err.response?.data?.detail ?? err.message)
    } finally {
      setTzSaving(false)
    }
  }

  const restartScheduler = async () => {
    setRestarting(true)
    setRestartResult(null)
    try {
      // Persist any pending schedule/timezone edits BEFORE restarting, so the
      // scheduler reads the new values on startup. This is what makes the button
      // a true one-click "apply" — no separate Save step required.
      const saved = await axios.post('/api/settings', settings)
      setSettings(saved.data)
      setOriginal(saved.data)
      if (timezone !== appliedTimezone) {
        const tzRes = await axios.post('/api/settings/timezone', { timezone })
        setTimezone(tzRes.data.timezone)
        setTimezoneOriginal(tzRes.data.timezone)
      }
      const res = await axios.post('/api/restart-scheduler')
      const detail = res.data.container ?? (res.data.pid ? `PID ${res.data.pid}` : 'success')
      // Scheduler is now running on the persisted values — mark them applied so
      // the prompt clears (it only clears here, never on a plain Save).
      setAppliedExecTime(saved.data?.execution_time ?? settings.execution_time)
      setAppliedTimezone(timezone)
      setRestartResult({ ok: true, text: `Scheduler restarted (${detail})` })
    } catch (err) {
      setRestartResult({ ok: false, text: err.response?.data?.detail ?? 'Restart failed — check logs' })
    } finally {
      setRestarting(false)
    }
  }

  const openModal = async () => {
    setShowModal(true)
    setConfirm('')
    if (settings.trading_mode !== 'live') {
      setLiveReady(null)
      setLiveMissing([])
      setAccountMasked('')
      setLiveChecking(true)
      try {
        const res = await axios.get('/api/live-ready')
        setLiveReady(res.data.ready)
        setLiveMissing(res.data.missing)
        setAccountMasked(res.data.account_masked)
      } catch {
        setLiveReady(false)
        setLiveMissing(['Error checking live credentials — is the API running?'])
      } finally {
        setLiveChecking(false)
      }
    }
  }

  const switchMode = async () => {
    if (confirm !== 'CONFIRM') return
    const target = settings.trading_mode === 'live' ? 'paper' : 'live'
    setSwitching(true)
    try {
      await axios.post('/api/trading-mode', { mode: target, confirmation: 'CONFIRM' })
      setSettings(prev => ({ ...prev, trading_mode: target, ibkr_port: target === 'live' ? 4003 : 4004 }))
      setOriginal(prev => ({ ...prev, trading_mode: target }))
      setShowModal(false)
      setConfirm('')
      showMsg('success', `Switched to ${target.toUpperCase()} mode`)
    } catch (err) {
      showMsg('error', err.response?.data?.detail ?? err.message)
    } finally {
      setSwitching(false)
    }
  }

  const patchGateway = async () => {
    setPatching(true)
    setPatchResult(null)
    try {
      // Save settings first so the watchdog window moves to the new time too
      await axios.post('/api/settings', settings)
      setOriginal(s => ({ ...s, auto_restart_time: settings.auto_restart_time, auto_restart_suppress_mins: settings.auto_restart_suppress_mins }))
      const res = await axios.post('/api/gateway/patch-restart-time', {
        auto_restart_time: settings.auto_restart_time ?? '11:59 PM',
      })
      setPatchResult({ ok: res.data.restarting,
        text: res.data.restarting
          ? `Gateway restarting now — will use ${settings.auto_restart_time} from tonight onwards (~30–60s to come back up)`
          : `Failed: ${res.data.detail}`
      })
    } catch (err) {
      setPatchResult({ ok: false, text: err.response?.data?.detail ?? 'Patch failed' })
    } finally {
      setPatching(false)
    }
  }

  const resetGateway = async () => {
    if (!window.confirm('Reset IB Gateway installation? This wipes the settings volume and reinstalls (~2 min). Gateway will be unavailable during reset.')) return
    setResettingGw(true)
    setResetGwResult(null)
    try {
      const res = await axios.post('/api/gateway/reset-installation')
      setResetGwResult({ ok: true, text: res.data.message })
    } catch (err) {
      setResetGwResult({ ok: false, text: err.response?.data?.detail ?? 'Reset failed' })
    } finally {
      setResettingGw(false)
    }
  }

  const refreshWeeklyToken = async () => {
    if (!window.confirm('Restart IB Gateway to refresh the weekly IB Key token? You will get an IB Key approval push on your phone — approve it to complete the restart (~30–60s).')) return
    setRefreshingToken(true)
    setRefreshTokenResult(null)
    try {
      const res = await axios.post('/api/gateway/refresh-token')
      setRefreshTokenResult({ ok: true, text: res.data.message })
    } catch (err) {
      setRefreshTokenResult({ ok: false, text: err.response?.data?.detail ?? 'Refresh failed' })
    } finally {
      setRefreshingToken(false)
    }
  }

  // Format an ISO timestamp like "Sun, Jun 1 at 9:30 PM" in the viewer's local
  // timezone. Used for both the established time and the next reset — the reset
  // ISO carries ET offset but renders in local time, matching the established line.
  const fmtTokenTime = (iso) => {
    if (!iso) return ''
    try {
      const d = new Date(iso)
      const day  = d.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' })
      const time = d.toLocaleTimeString(undefined, { hour: 'numeric', minute: '2-digit' })
      return `${day} at ${time}`
    } catch { return iso }
  }

  const isDirty = JSON.stringify(settings) !== JSON.stringify(original)

  // Raise the shared "unsaved changes" flag whenever the form (or the
  // separately-saved timezone) differs from its saved baseline, so navigating
  // away — a sidebar click or a tab close — warns first. Clear it on unmount.
  const unsaved = isDirty || timezone !== timezoneOriginal
  useEffect(() => {
    setDirty(unsaved)
    return () => setDirty(false)
  }, [unsaved, setDirty])

  const DEFAULTS = {
    fund_budget: 250000, goal_pct: 0.24, num_positions: 5, positions_per_50k: false,
    max_position_size: 70000, max_delta: 0.21, min_buffer_pct: 0.05,
    earnings_filter_days: 7, wheel_cc_ignore_earnings_filter: true,
    wheel_retention_market_cap_min: 5000000000,
    wheel_sell_when_cc_below_assigned: false, csp_only_mode: false,
    vix_stress_enabled: false, vix_stress_level: 20, vix_stress_delta: 0.10,
    trend_filter_enabled: false,
    wheel_cover_all_shares: true,
    wheel_allow_add_to_position: false,
    wheel_stop_loss_enabled: true, stop_loss_pct: 0.10, compound_enabled: true, cash_account: false,
    trader_max_delta: 0.22, max_spread_pct: 0.20, min_bid_yield_pct: 0.01, max_spread_hard_cap: 0.50,
    min_oi_notional: 1000000, min_oi_order_multiple: 5, excluded_tickers: [],
    dry_run: false, discord_webhook_enabled: true, execution_time: '10:00',
    auto_restart_time: '11:59 PM', auto_restart_suppress_mins: 30,
    auto_update_enabled: false, show_verse_of_the_day: true,
    cash_park_enabled: false, cash_park_instrument: 'QQQ', cash_park_include_premiums: false, csp_topup_enabled: false,
  }

  const resetToDefaults = () => {
    setSettings(prev => ({ ...prev, ...DEFAULTS }))
    setConfirmReset(false)
    showMsg('success', 'Reset to defaults — save to apply')
  }

  if (!settings) return (
    <div className="flex items-center justify-center h-64">
      <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-blue-500" />
    </div>
  )

  const isLive = settings.trading_mode === 'live'

  return (
    <div className="max-w-2xl space-y-5">
      {/* Hidden file input pinned to the viewport origin. Fixed positioning
          (no clip / negative margin) means the browser's "scroll focused
          element into view" is a no-op — the page never jumps when the
          native file dialog opens. */}
      <input
        ref={fileInputRef}
        type="file"
        accept=".xml,text/xml"
        tabIndex={-1}
        aria-hidden="true"
        style={{
          position: 'fixed',
          top: 0,
          left: 0,
          width: 1,
          height: 1,
          opacity: 0,
          pointerEvents: 'none',
        }}
        onChange={e => {
          const file = e.target.files?.[0]
          if (!file) return
          const reader = new FileReader()
          reader.onload = ev => setReconXml(ev.target.result)
          reader.readAsText(file)
          e.target.value = ''
        }}
      />
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-xl font-bold text-gray-900 dark:text-white mb-1">Settings</h1>
          <div className="text-gray-500 text-sm">Hot-reloads on every API call — no restart needed</div>
        </div>
        <div className="flex items-center gap-2">
          {confirmReset ? (
            <>
              <span className="text-xs text-gray-500 dark:text-gray-400 hidden sm:inline">Reset all to defaults?</span>
              <button
                onClick={() => setConfirmReset(false)}
                className="px-3 py-2 text-sm text-gray-600 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white border border-gray-200 dark:border-gray-700 rounded-lg transition-colors"
              >
                Cancel
              </button>
              <button
                onClick={resetToDefaults}
                className="flex items-center gap-2 px-3 py-2 bg-red-600 hover:bg-red-500 text-white text-sm font-medium rounded-lg transition-colors"
              >
                <RotateCcw size={13} />
                Confirm Reset
              </button>
            </>
          ) : (
            <button
              onClick={() => setConfirmReset(true)}
              className="flex items-center gap-2 px-3 py-2 text-sm text-gray-500 dark:text-gray-400 hover:text-gray-700 dark:hover:text-gray-200 border border-gray-200 dark:border-gray-700 rounded-lg transition-colors"
            >
              <RotateCcw size={13} />
              Reset
            </button>
          )}
          <button
            onClick={save}
            disabled={saving || !isDirty}
            className="flex items-center gap-2 px-4 py-2 bg-blue-600 hover:bg-blue-500 disabled:opacity-50 disabled:cursor-not-allowed text-white text-sm font-medium rounded-lg transition-colors"
          >
            <Save size={14} />
            {saving ? 'Saving...' : isDirty ? 'Save Changes' : 'Saved'}
          </button>
        </div>
      </div>

      {/* Toast message */}
      {msg && (
        <div className={`flex items-center gap-2 px-4 py-3 rounded-lg text-sm ${
          msg.type === 'success'
            ? 'bg-green-900/30 border border-green-800 text-green-400'
            : 'bg-red-900/30 border border-red-800 text-red-400'
        }`}>
          {msg.type === 'success' ? <CheckCircle size={15} /> : <AlertTriangle size={15} />}
          {msg.text}
        </div>
      )}

      {/* Fund Settings */}
      <Section title="Fund Settings" emoji="💰">
        {/* Strategy track. A track is not a stored field — it IS the settings
            it pins, so picking one just stages those toggles (they visibly
            move below) and Save writes them normally. Which track you are on
            is therefore always derived from what is actually on disk, and
            changing any pinned setting by hand drops you to Custom on its own.
            Custom is a RESULT, never a choice: there is nothing for it to
            write, so it renders as a state, not a button. */}
        {trackDefs.length > 0 && (() => {
          const active   = resolveTrack(settings)
          const isCustom = active?.id === 'YRVI-Custom'
          return (
            <div className="pb-1">
              <div className="flex items-baseline justify-between gap-2 mb-2">
                <span className="text-sm font-semibold text-gray-900 dark:text-white">Strategy Track</span>
                <span className={`text-xs font-bold px-2 py-0.5 rounded-full border ${
                  isCustom
                    ? 'bg-gray-100 text-gray-600 border-gray-300 dark:bg-gray-800 dark:text-gray-400 dark:border-gray-700'
                    : 'bg-purple-100 text-purple-700 border-purple-300 dark:bg-purple-900/40 dark:text-purple-300 dark:border-purple-800'
                }`}>
                  {active ? `${active.emoji} ${active.id}` : '—'}
                </span>
              </div>
              <p className="text-xs text-gray-500 dark:text-gray-600 mb-3 leading-relaxed">
                Picks a tested combination of the wheel settings below in one step. The
                badge always reflects the settings as they actually are — adjust any of
                them yourself and it becomes Custom.
              </p>
              <div className="grid gap-2 sm:grid-cols-2">
                {trackDefs.filter(t => t.id !== 'YRVI-Custom').map(t => {
                  const on = active?.id === t.id
                  const soon = !!t.coming_soon   // shown, not selectable yet
                  return (
                    <button
                      key={t.id}
                      type="button"
                      onClick={() => !soon && applyTrack(t)}
                      disabled={soon}
                      aria-pressed={on}
                      title={soon ? `${t.description} (Coming soon.)` : t.description}
                      className={`text-left rounded-lg border p-3 transition ${
                        soon
                          ? 'border-dashed border-gray-200 dark:border-gray-800 opacity-60 cursor-not-allowed'
                          : on
                          ? 'border-purple-400 bg-purple-50 dark:bg-purple-900/20 dark:border-purple-700 ring-1 ring-purple-300 dark:ring-purple-800'
                          : 'border-gray-200 dark:border-gray-800 hover:border-gray-300 dark:hover:border-gray-700 hover:bg-gray-50 dark:hover:bg-gray-900/40'
                      }`}
                    >
                      <div className="flex items-center gap-1.5">
                        <span>{t.emoji}</span>
                        <span className="text-sm font-semibold text-gray-900 dark:text-white">{t.name}</span>
                        {soon && (
                          <span className="ml-auto text-[10px] font-semibold uppercase tracking-wide px-1.5 py-0.5 rounded bg-gray-100 text-gray-500 dark:bg-gray-800 dark:text-gray-400">
                            Coming soon
                          </span>
                        )}
                      </div>
                      <div className="text-[11px] font-mono text-gray-400 dark:text-gray-600 mt-0.5">{t.id}</div>
                      <div className="text-xs text-gray-500 dark:text-gray-500 mt-1 leading-snug">{t.short}</div>
                    </button>
                  )
                })}
              </div>
              {isCustom && (
                <p className="mt-2 text-xs text-gray-500 dark:text-gray-600 leading-relaxed">
                  🔧 Your settings don’t match a named track. Nothing is wrong — the
                  results just aren’t comparable to the tracked funds. Pick one above
                  to snap back to it.
                </p>
              )}
              {active && !isCustom && (
                <p className="mt-2 text-xs text-gray-500 dark:text-gray-600 leading-relaxed">
                  {active.description}
                </p>
              )}
            </div>
          )
        })()}
        {/* VIX stress rule — part of YRVI-CSP-M (pinned in tracks.py), so it is shown
            only on monthly CSP-only settings. It stays visible when switched off, so
            a box that turned it off (now Custom) can turn it back on. */}
        {settings.csp_only_mode && settings.option_tenor === 'monthly' && (
          <div className="rounded-lg border border-purple-200 dark:border-purple-900/60 bg-purple-50/40 dark:bg-purple-900/10 p-3 space-y-3">
            <Toggle
              label="🌡️ VIX Stress Rule"
              sub="Part of YRVI-CSP-M. When the live VIX is above the level below at the Monday entry, new monthly puts target the stress delta instead of ~0.20. Every put must still pay the Min Bid Yield. If the VIX can't be read, the run trades normally. Turning it off makes this box Custom."
              checked={!!settings.vix_stress_enabled}
              onChange={v => set('vix_stress_enabled', v)}
            />
            {settings.vix_stress_enabled && (
              <>
                <SliderRow
                  label="VIX Level"
                  value={settings.vix_stress_level ?? 20}
                  min={15} max={35} step={1}
                  format={v => v.toFixed(0)}
                  onChange={v => set('vix_stress_level', v)}
                  description={`Stressed when the live VIX is above ${(settings.vix_stress_level ?? 20).toFixed(0)} at the Monday run`}
                />
                <SliderRow
                  label="Stress Delta"
                  value={settings.vix_stress_delta ?? 0.10}
                  min={0.05} max={0.15} step={0.01}
                  format={v => v.toFixed(2)}
                  onChange={v => set('vix_stress_delta', v)}
                  description="Target put delta while stressed (normal is ~0.20)"
                />
                <p className="text-xs text-gray-500 dark:text-gray-600">
                  Backtest 2017–2026 (VIX 20, 0.10 delta): worst drawdown −25% → −17% at about the same return. Most of that came from one entry (Feb 24, 2020), so it reads the live VIX on the run day.
                </p>
              </>
            )}
          </div>
        )}
        {/* YRVI-MT 🚢 — what the trend filter will do this week (the website's frozen
            Friday decision) and the run-time match with the website fund. */}
        {mtOn && (
          <div className="rounded-lg border border-sky-200 dark:border-sky-900/60 bg-sky-50/40 dark:bg-sky-900/10 p-3 space-y-2 text-xs leading-relaxed">
            <div className="text-sm font-semibold text-gray-900 dark:text-white">🚢 Trend Filter this week</div>
            {!trendWeek ? (
              <div className="text-gray-500">Reading the website's weekly snapshot…</div>
            ) : trendWeek.ok ? (
              <div className="text-gray-700 dark:text-gray-300">
                Friday {trendWeek.observation_date} close → week of {trendWeek.entry_date}:{' '}
                <span className="font-semibold">
                  {trendWeek.csp_gate ? `puts OPEN (${trendWeek.candidates} ranked name${trendWeek.candidates === 1 ? '' : 's'})`
                    : trendWeek.park_gate ? 'QQQ park ON — no new puts'
                    : 'both gates closed — cash'}
                </span>
                {!trendWeek.tradeable && <span className="text-gray-500"> · preview (trades on {trendWeek.entry_date})</span>}
              </div>
            ) : (
              <div className="text-amber-700 dark:text-amber-400">
                No valid snapshot ({trendWeek.status}{trendWeek.reasons?.length ? `: ${trendWeek.reasons.join(', ')}` : ''}).
                {' '}If that's still true on Monday, the box makes no MT trades that week, same as the website fund.
              </div>
            )}
            <div className={settings.execution_time === '10:00' ? 'text-gray-500 dark:text-gray-500' : 'text-amber-700 dark:text-amber-400'}>
              The website fund enters at 1:00 PM ET (10:00 AM PT). This box runs Monday at {settings.execution_time ?? '10:00'} ({timezone || 'local time'})
              {settings.execution_time === '10:00' ? '.' : ' — set Execution Time to the 1:00 PM ET equivalent to trade at the same prices.'}
            </div>
            <div className="text-gray-500 dark:text-gray-500">
              Puts only when SPY closed at or below its 50-day average; spare cash holds QQQ across weeks in an uptrend;
              assigned shares are never sold; a VIX spike (above 1.75× its 50-day average) drops new puts to ~0.10 delta.
              Number of Positions and the cash sweep settings don't apply on this track.
            </div>
          </div>
        )}
        <SliderRow label="Initial Fund Budget"  value={settings.fund_budget}      min={10000}  max={2000000} step={10000} format={v => `$${v.toLocaleString()}`} onChange={v => set('fund_budget', v)} />
        <SliderRow
          label="Annual Goal %"
          value={settings.goal_pct ?? 0.24}
          min={0.06} max={0.60} step={0.02}
          format={v => `${(v * 100).toFixed(0)}%`}
          onChange={v => set('goal_pct', v)}
          description={`Target annual return as % of fund budget. Drives both goal bars: premium goal = $${Math.round((settings.fund_budget ?? 250000) * (settings.goal_pct ?? 0.24)).toLocaleString()}, account-value target = $${Math.round((settings.fund_budget ?? 250000) * (1 + (settings.goal_pct ?? 0.24))).toLocaleString()}. Default 24% ≈ 2%/month.`}
        />
        <div className="border-t border-gray-200 dark:border-gray-800 pt-3">
          <Toggle
            label="Compound Weekly"
            sub="Use IBKR net liquidation as the deployment budget each Monday — grows with realized gains"
            checked={settings.compound_enabled !== false}
            onChange={v => set('compound_enabled', v)}
          />
          {settings.compound_enabled === false && (
            <p className="mt-2 text-xs text-gray-500 dark:text-gray-600">
              Fixed budget — always deploying ${(settings.fund_budget ?? 250000).toLocaleString()} regardless of account growth.
            </p>
          )}
        </div>
        {settings.compound_enabled !== false && (
          <div className="border-t border-gray-200 dark:border-gray-800 pt-3">
            <Toggle
              label="Cash Account (no margin)"
              sub="Deploy IBKR Buying Power directly as the CSP budget. Only enable on a true cash account — Buying Power is real settled cash and already excludes capital tied up in wheel stock, so reserved capital is not subtracted again."
              checked={settings.cash_account === true}
              onChange={v => set('cash_account', v)}
            />
            {settings.cash_account === true && (
              <p className="mt-2 text-xs text-amber-500 dark:text-amber-400">
                Reserved wheel capital is NOT subtracted from the budget in this mode. Do not enable on a margin account — you'd deploy leverage.
              </p>
            )}
          </div>
        )}
        <Toggle
          label="One position per $50K"
          sub="Match the website funds: one put per $50K of account value, never fewer than 2 (5 at $250K, 6 at $300K). The count grows or shrinks with the account each Monday, and the money is split evenly across the positions. Off = the fixed # Positions below."
          checked={!!settings.positions_per_50k}
          onChange={v => set('positions_per_50k', v)}
        />
        {settings.positions_per_50k ? (
          <p className="mt-1 text-xs text-gray-500 dark:text-gray-400"># Positions is set by account value while this is on.</p>
        ) : (
          <SliderRow label="# Positions"  value={settings.num_positions}    min={1}      max={10}                  format={v => `${v} positions`}           onChange={v => set('num_positions', v)} />
        )}
        <SliderRow label="Max Position" value={settings.max_position_size} min={10000} max={200000}  step={5000}  format={v => `$${v.toLocaleString()}`} onChange={v => set('max_position_size', v)} />
        {settings.compound_enabled !== false && (
          <p className="mt-1 text-xs text-amber-500 dark:text-amber-400">Max Position ignored in compound mode — each slot is sized by net balance ÷ # positions.</p>
        )}
      </Section>

      {/* Cash Sweep */}
      <Section title="Cash Sweep" emoji="🅿️">
        <Toggle
          label="Sell more puts with spare cash first"
          sub="After every slot fills, use the leftover cash plus this week's premium to sell extra contracts of this week's puts (one at a time, spread across them), then one more ranked name if a contract still fits. Whatever's left goes to the sweep below. Every extra contract passes the same delta, spread and bid-yield checks. Never uses margin; off on Trend Filter and outside a monthly entry window."
          checked={!!settings.csp_topup_enabled}
          onChange={v => set('csp_topup_enabled', v)}
        />
        <Toggle
          label="Park leftover cash each week"
          sub="After Monday's option workflow, buy the instrument below with the undeployed remainder, then sell it on the week's last trading day — so idle cash keeps working."
          checked={!!settings.cash_park_enabled}
          onChange={v => set('cash_park_enabled', v)}
        />
        {settings.cash_park_enabled && (
          <>
            <div>
              <div className="text-gray-700 dark:text-gray-300 text-sm">Instrument</div>
              <div className="text-gray-500 dark:text-gray-600 text-xs mt-0.5 mb-2">
                QQQ for growth exposure. SGOV (T-bill ETF) is near-zero-risk — mainly useful for accounts under ~$10K, since IBKR already pays interest on idle cash above that.
              </div>
              <div className="inline-flex rounded-lg border border-gray-200 dark:border-gray-700 overflow-hidden">
                {['QQQ', 'SGOV'].map(sym => (
                  <button
                    key={sym}
                    type="button"
                    onClick={() => set('cash_park_instrument', sym)}
                    className={`px-4 py-1.5 text-sm font-mono transition-colors ${
                      (settings.cash_park_instrument || 'QQQ') === sym
                        ? 'bg-blue-600 text-white'
                        : 'bg-white dark:bg-gray-900 text-gray-600 dark:text-gray-400 hover:bg-gray-50 dark:hover:bg-gray-800'
                    }`}
                  >
                    {sym}
                  </button>
                ))}
              </div>
            </div>
            <Toggle
              label="Also park this week's premiums"
              sub="Include the CSP + covered-call premium collected this week on top of the leftover cash. Off = remainder cash only."
              checked={!!settings.cash_park_include_premiums}
              onChange={v => set('cash_park_include_premiums', v)}
            />
            <p className="text-xs text-gray-500 dark:text-gray-600">
              Parks idle settled cash only (never margin). When all option slots are filled it uses the full idle amount; a 10% net-liq safety cap applies only if some slots went unfilled that week.
            </p>
          </>
        )}
      </Section>

      {/* Screener Filters */}
      <Section title="Screener Filters" emoji="📐">
        <SliderRow label="Max Delta"      value={settings.max_delta ?? 0.21}            min={0.10} max={0.30} step={0.01} format={v => v.toFixed(2)}                onChange={v => set('max_delta', v)}
          description="Screener: only pick puts whose 20-delta strike is at or under this. The live re-check at order time is Trader Max Delta (Liquidity Filters)." />
        <SliderRow label="Min Buffer %"   value={settings.min_buffer_pct ?? 0.05}       min={0.03} max={0.20} step={0.01} format={v => `${(v * 100).toFixed(0)}%`} onChange={v => set('min_buffer_pct', v)}
          description="Screener: strike must sit at least this far below the stock price" />
        <SliderRow label="Earnings Window" value={settings.earnings_filter_days ?? 7} min={0}    max={30}              format={v => `${v} days`}                  onChange={v => set('earnings_filter_days', v)}
          description="Screener: skip new puts on names reporting within this many days (0 = off). Weekly puts only — monthly always clears its whole expiry." />
        <div className="border-t border-gray-200 dark:border-gray-800 pt-3">
          <TickerExcludeInput value={settings.excluded_tickers ?? []} onChange={v => set('excluded_tickers', v)} />
        </div>
        <div className="border-t border-gray-200 dark:border-gray-800 pt-3">
          <Toggle
            label="Ignore Earnings for Wheel CCs"
            sub="ON (default): keep held positions through earnings and write the CC. OFF: sell shares before earnings to dodge the gap. No effect on new CSP entries."
            checked={!!settings.wheel_cc_ignore_earnings_filter}
            onChange={v => set('wheel_cc_ignore_earnings_filter', v)}
          />
        </div>
        <div className="border-t border-gray-200 dark:border-gray-800 pt-3">
          <SliderRow
            label="Wheel Retention Mkt Cap"
            value={settings.wheel_retention_market_cap_min ?? 5000000000}
            min={1000000000} max={10000000000} step={500000000}
            format={v => `$${(v / 1e9).toFixed(1)}B`}
            onChange={v => set('wheel_retention_market_cap_min', v)}
            description="Keep wheeling a held name down to this market cap, even if below the 10B entry floor — sell only if it falls further"
          />
        </div>
        <div className="border-t border-gray-200 dark:border-gray-800 pt-3">
          <Toggle
            label="CSP Only (No Covered Calls)"
            sub="Default OFF: after an assignment the fund wheels — it writes covered calls on the shares. Turn ON to run cash-secured puts only: assigned shares are sold at market on Monday and the proceeds go straight back into that morning's CSP budget."
            checked={!!settings.csp_only_mode}
            onChange={v => set('csp_only_mode', v)}
          />
          {settings.csp_only_mode && (
            <div className="mt-2 text-xs text-gray-500 dark:text-gray-600 leading-relaxed">
              ⏱ Shares are sold at the weekly wheel check
              {wheelCheckTime(settings.execution_time)
                ? <span className="font-medium text-gray-600 dark:text-gray-400"> ({wheelCheckTime(settings.execution_time)})</span>
                : null}, not the moment they're assigned — an assignment lands after
              Friday's close, so the shares are held over the weekend and sold at
              Monday's open. Holdings that already have a covered call open are left
              alone until it expires or is called away; the app never buys back a
              covered call. The covered-call settings below are unused while this is on.
            </div>
          )}
        </div>
        <div className="border-t border-gray-200 dark:border-gray-800 pt-3">
          <Toggle
            label="Sell Shares Instead of Below-Cost CC"
            sub="Default OFF: an underwater holding with no CC at/above cost writes a 20-delta CC below cost (keeps shares + premium). Turn ON to force-sell those shares at market instead, like the old behavior."
            checked={!!settings.wheel_sell_when_cc_below_assigned}
            onChange={v => set('wheel_sell_when_cc_below_assigned', v)}
          />
        </div>
        <div className="border-t border-gray-200 dark:border-gray-800 pt-3">
          <Toggle
            label="Auto-Cover Uncovered Shares"
            sub="Default ON: automatically finishes covering any shares that don't yet have a covered call (e.g. when a CC order only partly filled), selling the remaining calls at the same strike and expiry. Turn OFF to leave partially-covered holdings as they are."
            checked={!!settings.wheel_cover_all_shares}
            onChange={v => set('wheel_cover_all_shares', v)}
          />
        </div>
        <div className="border-t border-gray-200 dark:border-gray-800 pt-3">
          <Toggle
            label="Allow Adding to an Existing Position"
            sub="Default OFF (one position per ticker): the CSP pipeline won't open a new cash-secured put on a stock you already hold shares of — avoids building a second tranche at a different strike. Turn ON to allow adding to an existing position."
            checked={!!settings.wheel_allow_add_to_position}
            onChange={v => set('wheel_allow_add_to_position', v)}
          />
        </div>
        <div className="border-t border-gray-200 dark:border-gray-800 pt-3">
          <Toggle
            label="Stop Loss on Wheel Holdings"
            sub="Default ON: sell a holding on Monday if price has fallen below assigned strike by this %. Turn OFF to only exit a wheel on assignment/call-away or a screener drop."
            checked={!!settings.wheel_stop_loss_enabled}
            onChange={v => set('wheel_stop_loss_enabled', v)}
          />
          {settings.wheel_stop_loss_enabled && (
            <div className="mt-3">
              <SliderRow
                label="Stop Loss %"
                value={settings.stop_loss_pct ?? 0.10}
                min={0} max={0.50} step={0.01}
                format={v => `${(v * 100).toFixed(0)}%`}
                onChange={v => set('stop_loss_pct', v)}
                description={`Sell if price falls more than ${((settings.stop_loss_pct ?? 0.10) * 100).toFixed(0)}% below assigned strike`}
              />
              {wheelCheckTime(settings.execution_time) && (
                <div className="mt-2 text-xs text-gray-500 dark:text-gray-600 leading-relaxed">
                  ⏱ Checked once a week at <span className="font-medium text-gray-600 dark:text-gray-400">{wheelCheckTime(settings.execution_time)}</span> — 5 min
                  before your {fmtExecTime(settings.execution_time)} execution time, so proceeds from any
                  sale are available to that morning's CSP budget. This is not an intraday
                  stop: a breach mid-week is only acted on at the next weekly run.
                </div>
              )}
            </div>
          )}
        </div>
      </Section>

      {/* Liquidity Filters */}
      <Section title="Liquidity Filters" emoji="💧">
        <SliderRow
          label="Trader Max Delta"
          value={settings.trader_max_delta ?? 0.22}
          min={0.15} max={0.30} step={0.01}
          format={v => v.toFixed(2)}
          onChange={v => set('trader_max_delta', v)}
          description="At order time the live IBKR delta must be at or under this; above it the trader scans lower strikes. Kept a notch above the screener's Max Delta to allow for Monday-morning drift."
        />
        <SliderRow
          label="Max Spread %"
          value={settings.max_spread_pct ?? 0.20}
          min={0.05} max={0.50} step={0.05}
          format={v => `${(v * 100).toFixed(0)}%`}
          onChange={v => set('max_spread_pct', v)}
          description="Skip if bid/ask spread exceeds this % of mid price"
        />
        <SliderRow
          label="Min Bid Yield %"
          value={settings.min_bid_yield_pct ?? 0.01}
          min={0.005} max={0.03} step={0.0025}
          format={v => `${(v * 100).toFixed(2)}%`}
          onChange={v => set('min_bid_yield_pct', v)}
          description="Minimum premium on every put (bid ÷ strike). Below it, a limit at mid is tried only if mid clears it; otherwise the put is skipped. Also lets a wide spread proceed at the bid."
        />
        <SliderRow
          label="Max Spread Hard Cap %"
          value={settings.max_spread_hard_cap ?? 0.50}
          min={0.25} max={1.00} step={0.05}
          format={v => `${(v * 100).toFixed(0)}%`}
          onChange={v => set('max_spread_hard_cap', v)}
          description="Always skip regardless of yield if spread exceeds this %"
        />
        <SliderRow
          label="Min OI Notional"
          value={settings.min_oi_notional ?? 1000000}
          min={250000} max={5000000} step={250000}
          format={v => `$${(v / 1e6).toFixed(2)}M`}
          onChange={v => set('min_oi_notional', v)}
          description="Skip if open-interest notional (OI × strike × 100) is below this — unless the order-size rule below passes"
        />
        <SliderRow
          label="…or OI ≥ N× Order Size"
          value={settings.min_oi_order_multiple ?? 5}
          min={0} max={20} step={1}
          format={v => (v > 0 ? `${v}×` : 'Off')}
          onChange={v => set('min_oi_order_multiple', v)}
          description={(settings.min_oi_order_multiple ?? 5) > 0
            ? `Also pass when open interest is at least ${settings.min_oi_order_multiple ?? 5}× the contracts being sold — so cheap names aren't held to the same dollar floor as $300 stocks`
            : 'Off — only the notional floor applies'}
        />
      </Section>

      {/* Execution */}
      <Section title="Execution" emoji="⚙️">
        {/* Monday execution time */}
        <div>
          <div className="text-gray-700 dark:text-gray-300 text-sm mb-2">⏰ Monday Execution Time (PST)</div>
          <select
            value={isPreset(settings.execution_time) ? settings.execution_time : 'custom'}
            onChange={e => {
              if (e.target.value !== 'custom') set('execution_time', e.target.value)
              // switching to custom: keep current value in the text input below
            }}
            className="w-full bg-gray-100 dark:bg-gray-800 border border-gray-200 dark:border-gray-700 text-gray-900 dark:text-white rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500"
          >
            {PRESET_TIMES.map(({ value, et, note }) => (
              <option key={value} value={value}>
                {value} PST ({et}){note ? ` — ${note}` : ''}
              </option>
            ))}
            <option value="custom">Custom (HH:MM PST)</option>
          </select>

          {!isPreset(settings.execution_time) && (
            <input
              type="text"
              placeholder="HH:MM (24-hr PST, e.g. 09:30)"
              value={settings.execution_time ?? ''}
              onChange={e => set('execution_time', e.target.value)}
              className="mt-2 w-full bg-gray-100 dark:bg-gray-800 border border-gray-200 dark:border-gray-700 text-gray-900 dark:text-white rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500"
            />
          )}

          {settings.execution_time && (
            <div className="mt-1.5 text-blue-500 dark:text-blue-400 text-xs font-medium">
              {fmtExecTime(settings.execution_time)}
            </div>
          )}

          <div className="mt-2 text-xs text-gray-500 dark:text-gray-600 leading-relaxed">
            Earlier = less liquidity and wider spreads.
            10:00 AM PST (1:00 PM ET) recommended for best fill prices.
            {wheelCheckTime(settings.execution_time) && (
              <span className="block mt-1">
                ⏱ This time moves the whole workflow. The wheel check — stop-loss sells and
                covered calls — runs 5 min earlier at{' '}
                <span className="font-medium text-gray-600 dark:text-gray-400">{wheelCheckTime(settings.execution_time)}</span>,
                so sale proceeds are in that morning's CSP budget.
              </span>
            )}
            {/^\d{2}:\d{2}$/.test(settings.execution_time || '') && settings.execution_time < MIN_EXEC_TIME && (
              <span className="block mt-1 text-amber-600 dark:text-amber-500">
                ⚠ Earliest allowed is 7:00 AM PST. The wheel check runs 5 min before execution and must price covered calls after the open — anything earlier has no option data. The scheduler will use 7:00 AM if you save an earlier time.
              </span>
            )}
          </div>
          {settings.execution_time !== appliedExecTime && (
            <div className="mt-2 flex items-center gap-3 flex-wrap">
              <span className="text-xs text-amber-600 dark:text-amber-500">
                ⚠ Restart scheduler for the new time to take effect (saves automatically).
              </span>
              <button
                onClick={restartScheduler}
                disabled={restarting}
                className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg border border-amber-600 text-amber-600 dark:text-amber-500 dark:border-amber-500 hover:bg-amber-50 dark:hover:bg-amber-900/20 disabled:opacity-60 disabled:cursor-wait transition-colors"
              >
                <RefreshCw size={11} className={restarting ? 'animate-spin' : ''} />
                {restarting ? 'Restarting…' : 'Restart Scheduler'}
              </button>
            </div>
          )}
          {restartResult && (
            <div className={`mt-1.5 text-xs font-medium ${restartResult.ok ? 'text-green-500' : 'text-red-400'}`}>
              {restartResult.ok ? '✅' : '❌'} {restartResult.text}
            </div>
          )}
        </div>

        <div className="border-t border-gray-200 dark:border-gray-800 pt-3">
          <Toggle label="Dry Run" sub="Simulate orders — no real trades placed" checked={settings.dry_run} onChange={v => set('dry_run', v)} />
          {isLive && !settings.dry_run && (
            <p className="mt-2 text-xs text-amber-600 dark:text-amber-400">
              You're in live trading — enable Dry Run above if you want to test without placing real orders.
            </p>
          )}
        </div>
      </Section>

      {/* IB Gateway */}
      <Section title="IB Gateway" emoji="🔌">
        {/* Weekly IB Key 2FA token */}
        <div className="space-y-2">
          <div className="flex items-center gap-1.5 text-gray-700 dark:text-gray-300 text-sm">
            <KeyRound size={14} /> Weekly IB Key Token
          </div>
          {!isLive ? (
            <div className="text-xs leading-relaxed text-gray-500 dark:text-gray-600">
              📄 Paper trading — IB Key 2FA isn't required, so there's no weekly token to manage.
              This applies only to live accounts.
            </div>
          ) : (
            <>
              {tokenStatus?.weekly_token_active ? (
                <div className="text-xs leading-relaxed text-green-600 dark:text-green-400">
                  ✅ Weekly token active{tokenStatus.weekly_token_established
                    ? <> — established {fmtTokenTime(tokenStatus.weekly_token_established)}</>
                    : null}
                  <span className="text-gray-500 dark:text-gray-600">
                    {' '}· Next reset: ~{fmtTokenTime(tokenStatus.weekly_token_next_reset)}
                  </span>
                </div>
              ) : (
                <div className="text-xs leading-relaxed text-amber-600 dark:text-amber-400">
                  🔑 No weekly token yet — the next gateway restart will require an IB Key approval on your phone.
                  {tokenStatus?.weekly_token_next_reset && (
                    <span className="text-gray-500 dark:text-gray-600">
                      {' '}Next scheduled reset: ~{fmtTokenTime(tokenStatus.weekly_token_next_reset)}.
                    </span>
                  )}
                </div>
              )}
              <div className="text-gray-500 dark:text-gray-600 text-xs leading-relaxed">
                Restarts IB Gateway to trigger your IB Key approval. Check your phone after clicking.
              </div>
              <button
                onClick={refreshWeeklyToken}
                disabled={refreshingToken || !tokenStatus?.weekly_token_refresh_enabled}
                className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg border border-blue-600 text-blue-500 hover:bg-blue-50 dark:hover:bg-blue-900/20 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
              >
                <KeyRound size={11} className={refreshingToken ? 'animate-pulse' : ''} />
                {refreshingToken ? 'Waiting for IB Key approval…' : '🔑 Refresh Weekly Token'}
              </button>
              {!tokenStatus?.weekly_token_refresh_enabled && !refreshingToken && (
                <div className="text-xs text-gray-500 dark:text-gray-600">
                  Disabled while this week's token is active — no approval needed until the next reset.
                </div>
              )}
              {refreshTokenResult && (
                <div className={`text-xs font-medium ${refreshTokenResult.ok ? 'text-green-500' : 'text-red-400'}`}>
                  {refreshTokenResult.ok ? '✅' : '❌'} {refreshTokenResult.text}
                </div>
              )}
            </>
          )}
        </div>

        <div className="border-t border-gray-200 dark:border-gray-800 pt-3">
          <div className="text-gray-700 dark:text-gray-300 text-sm mb-2">⏰ Daily Auto-Restart Time</div>
          <select
            value={settings.auto_restart_time ?? '11:59 PM'}
            onChange={e => { set('auto_restart_time', e.target.value); setPatchResult(null) }}
            className="w-full bg-gray-100 dark:bg-gray-800 border border-gray-200 dark:border-gray-700 text-gray-900 dark:text-white rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500"
          >
            {RESTART_TIME_OPTIONS.map(t => (
              <option key={t} value={t}>{t}{t === '11:59 PM' ? ' (default)' : ''}</option>
            ))}
          </select>
          <div className="mt-2 text-xs text-gray-500 dark:text-gray-600 leading-relaxed">
            IB Gateway restarts at this time each day to keep the session fresh. The gateway
            gets less stable the longer it runs, so a restart a few hours before your
            execution time means the week's run starts on a fresh gateway. Avoid times when a
            job is scheduled.
          </div>
          {restartHitsExecWindow(settings.auto_restart_time ?? '11:59 PM', settings.execution_time) && (
            <div className="mt-2 text-xs text-amber-600 dark:text-amber-500 leading-relaxed">
              ⚠️ This restart lands inside your execution window
              {wheelCheckTime(settings.execution_time)
                ? <> ({wheelCheckTime(settings.execution_time)} wheel check → an hour past
                  {' '}{fmtExecTime(settings.execution_time)})</>
                : null}. The gateway would be reconnecting while orders are being placed.
              Pick a time outside that window.
            </div>
          )}
        </div>

        <div className="border-t border-gray-200 dark:border-gray-800 pt-3">
          <SliderRow
            label="Restart Window"
            value={settings.auto_restart_suppress_mins ?? 30}
            min={10} max={60} step={5}
            format={v => `${v} min`}
            onChange={v => set('auto_restart_suppress_mins', v)}
            description="How long after the restart time to treat alerts as restart-related — alerts in this window say 'likely the daily restart' instead of 'manual restart required'"
          />
        </div>

        <div className="border-t border-gray-200 dark:border-gray-800 pt-3 space-y-2">
          <div className="text-gray-500 dark:text-gray-600 text-xs leading-relaxed">
            Alerts always fire, but within the restart window they say <em>"likely the daily restart — recovery message will follow"</em> instead of <em>"manual restart required."</em>{' '}
            <strong className="text-gray-700 dark:text-gray-400">Apply to Gateway</strong> saves the new time and restarts the gateway container immediately — it will come back up using the new restart time tonight and on every future restart.
          </div>
          <button
            onClick={patchGateway}
            disabled={patching}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg border border-blue-600 text-blue-500 hover:bg-blue-50 dark:hover:bg-blue-900/20 disabled:opacity-60 disabled:cursor-wait transition-colors"
          >
            <RefreshCw size={11} className={patching ? 'animate-spin' : ''} />
            {patching ? 'Restarting…' : 'Apply to Gateway'}
          </button>
          {patchResult && (
            <div className={`text-xs font-medium ${patchResult.ok ? 'text-green-500' : 'text-red-400'}`}>
              {patchResult.ok ? '✅' : '❌'} {patchResult.text}
            </div>
          )}
        </div>

        <div className="border-t border-gray-200 dark:border-gray-800 pt-3 space-y-2">
          <div className="text-gray-500 dark:text-gray-600 text-xs leading-relaxed">
            <strong className="text-gray-700 dark:text-gray-400">Reset Installation</strong> wipes the Gateway settings volume and reinstalls from scratch. Use this if Gateway is stuck or failing to connect after a version mismatch. Gateway will be unavailable for ~2 minutes.
          </div>
          {isLive && (
            <div className="flex items-start gap-1.5 text-xs leading-relaxed text-amber-600 dark:text-amber-400 rounded-lg border border-amber-300 dark:border-amber-700/50 bg-amber-50 dark:bg-amber-900/15 px-2.5 py-2">
              <AlertTriangle size={13} className="shrink-0 mt-0.5" />
              <span>Reset Installation also wipes the weekly auth token. A new IB Key 2FA approval will be required on your phone at the next restart.</span>
            </div>
          )}
          <button
            onClick={resetGateway}
            disabled={resettingGw}
            className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg border border-amber-600 text-amber-500 hover:bg-amber-50 dark:hover:bg-amber-900/20 disabled:opacity-60 disabled:cursor-wait transition-colors"
          >
            <RefreshCw size={11} className={resettingGw ? 'animate-spin' : ''} />
            {resettingGw ? 'Resetting…' : 'Reset Installation'}
          </button>
          {resetGwResult && (
            <div className={`text-xs font-medium ${resetGwResult.ok ? 'text-green-500' : 'text-red-400'}`}>
              {resetGwResult.ok ? '✅' : '❌'} {resetGwResult.text}
            </div>
          )}
        </div>
      </Section>

      {/* Timezone */}
      <Section title="Timezone" emoji="🌐">
        <div>
          <div className="text-gray-700 dark:text-gray-300 text-sm mb-2">Scheduler timezone</div>
          <select
            value={timezone}
            onChange={e => setTimezone(e.target.value)}
            className="w-full bg-gray-100 dark:bg-gray-800 border border-gray-200 dark:border-gray-700 text-gray-900 dark:text-white rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-blue-500"
          >
            {TIMEZONES.map(({ value, label }) => (
              <option key={value} value={value}>{label}</option>
            ))}
          </select>

          <div className="mt-2 text-xs text-gray-500 dark:text-gray-600 leading-relaxed">
            Cron jobs (Monday execution, weekly preview, daily monitor) fire at the local wall-clock time in this zone.
          </div>

          <div className="mt-3 flex items-center gap-3 flex-wrap">
            <button
              onClick={saveTimezone}
              disabled={tzSaving || timezone === timezoneOriginal}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg bg-blue-600 hover:bg-blue-500 text-white disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
            >
              <Save size={11} />
              {tzSaving ? 'Saving…' : 'Save Timezone'}
            </button>
            {timezone !== appliedTimezone && (
              <span className="text-xs text-amber-600 dark:text-amber-500">
                ⚠ Restart scheduler for the change to take effect (saves automatically).
              </span>
            )}
            <button
              onClick={restartScheduler}
              disabled={restarting}
              className="flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium rounded-lg border border-amber-600 text-amber-600 dark:text-amber-500 dark:border-amber-500 hover:bg-amber-50 dark:hover:bg-amber-900/20 disabled:opacity-60 disabled:cursor-wait transition-colors"
            >
              <RefreshCw size={11} className={restarting ? 'animate-spin' : ''} />
              {restarting ? 'Restarting…' : 'Restart Scheduler'}
            </button>
          </div>
        </div>
      </Section>

      {/* Appearance */}
      <Section title="Appearance" emoji="🎨">
        <div>
          <div className="text-gray-700 dark:text-gray-300 text-sm mb-3">Theme</div>
          <div className="flex gap-2">
            {THEME_OPTIONS.map(({ value, label, icon: Icon }) => (
              <button
                key={value}
                onClick={() => setTheme(value)}
                className={`flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-medium border transition-colors ${
                  theme === value
                    ? 'bg-blue-600 text-white border-blue-600'
                    : 'bg-gray-100 dark:bg-gray-800 text-gray-600 dark:text-gray-400 border-gray-200 dark:border-gray-700 hover:border-gray-300 dark:hover:border-gray-600 hover:text-gray-900 dark:hover:text-white'
                }`}
              >
                <Icon size={14} />
                {label}
              </button>
            ))}
          </div>
        </div>
        <div className="pt-4 border-t border-gray-100 dark:border-gray-800">
          <Toggle
            label="Words of Encouragement"
            sub="Show a daily Bible verse on the Help page"
            checked={settings.show_verse_of_the_day !== false}
            onChange={v => set('show_verse_of_the_day', v)}
          />
        </div>
      </Section>

      {/* Trading Mode — prominent */}
      <div className={`border-2 rounded-xl p-5 space-y-4 ${
        isLive ? 'border-green-700 bg-green-900/10' : 'border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900'
      }`}>
        <div className="text-gray-900 dark:text-white font-semibold text-sm flex items-center gap-2">
          <span>🔄</span> Trading Mode
        </div>

        <div className="flex items-center justify-between">
          <div>
            <div className="text-gray-500 text-sm mb-1">Current mode</div>
            <span className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-full text-sm font-bold border ${
              isLive
                ? 'bg-green-900/50 text-green-400 border-green-700 animate-pulse'
                : 'bg-blue-900/40 text-blue-400 border-blue-800'
            }`}>
              {isLive ? '🟢 LIVE TRADING' : '📄 PAPER TRADING'}
            </span>
            <div className="text-gray-500 dark:text-gray-600 text-xs mt-2">
              IBKR port: {settings.ibkr_port} ({isLive ? '4003 = live' : '4004 = paper'})
            </div>
          </div>
          <button
            onClick={openModal}
            className={`px-4 py-2 text-sm font-medium rounded-lg border transition-colors ${
              isLive
                ? 'border-blue-700 text-blue-400 hover:bg-blue-900/30'
                : 'border-red-700 text-red-400 hover:bg-red-900/30'
            }`}
          >
            Switch to {isLive ? 'Paper' : 'Live'}
          </button>
        </div>

        {isLive && (
          <div className="flex items-center gap-2 bg-amber-50 dark:bg-amber-900/20 border border-amber-400 dark:border-amber-700 rounded-lg px-3 py-2">
            <AlertTriangle size={14} className="text-amber-600 dark:text-amber-400 shrink-0" />
            <span className="text-amber-700 dark:text-amber-400 text-xs font-medium">
              Live mode active — all trades use real money
            </span>
          </div>
        )}
      </div>

      {/* Notifications */}
      <Section title="Notifications" emoji="🔔">
        <Toggle
          label="Discord Webhook"
          sub="Post trade results and alerts to Discord"
          checked={settings.discord_webhook_enabled}
          onChange={v => set('discord_webhook_enabled', v)}
        />
        <button
          onClick={testDiscord}
          disabled={testing}
          className="flex items-center gap-2 text-sm text-gray-600 dark:text-gray-400 hover:text-gray-900 dark:hover:text-white border border-gray-200 dark:border-gray-700 hover:border-gray-300 dark:hover:border-gray-600 px-3 py-2 rounded-lg transition-colors w-full"
        >
          <Send size={13} />
          {testing ? 'Sending...' : 'Send test notification'}
        </button>
      </Section>

      {/* Software Updates */}
      <Section title="Software Updates" emoji="⬆️">
        <Toggle
          label="Auto-Update"
          sub="Automatically apply updates Wed–Fri at 3 AM — keeps bug fixes rolling out without manual action"
          checked={!!settings.auto_update_enabled}
          onChange={v => set('auto_update_enabled', v)}
        />
        {settings.auto_update_enabled && (
          <p className="mt-1 text-xs text-gray-500 dark:text-gray-600 leading-relaxed">
            Updates run at 3:00 AM Wednesday through Friday — safe even on holiday weeks when
            Tuesday becomes the execution day. A Discord alert fires when an update is applied.
          </p>
        )}
        {isLive && (
          <div className="mt-2 flex items-start gap-1.5 text-xs leading-relaxed text-amber-600 dark:text-amber-400 rounded-lg border border-amber-300 dark:border-amber-700/50 bg-amber-50 dark:bg-amber-900/15 px-2.5 py-2">
            <AlertTriangle size={13} className="shrink-0 mt-0.5" />
            <span>
              Every update restarts IB Gateway, which on a <strong>live</strong> account requires
              a fresh IB Key 2FA approval on your phone. With Auto-Update on, that prompt fires
              unattended at 3 AM — if no one approves it, the gateway stays logged out and trading
              is paused until you do. Leave Auto-Update off unless you'll be available to approve,
              or plan to apply updates manually while you're at the computer.
            </span>
          </div>
        )}
      </Section>

      {/* System Control */}
      <Section title="System Control" emoji="⛔">
        <div className="space-y-4">

          {/* A — Pause / Resume Trading */}
          <div className="flex items-start justify-between gap-4 pb-4 border-b border-gray-100 dark:border-gray-800">
            <div className="flex-1">
              <div className="text-sm font-medium text-gray-900 dark:text-white flex items-center gap-2">
                {tradingPaused
                  ? <><span className="h-2 w-2 rounded-full bg-yellow-400 inline-block" /> Trading is paused</>
                  : <><span className="h-2 w-2 rounded-full bg-green-500 inline-block" /> Trading is active</>}
              </div>
              <div className="text-xs text-gray-500 dark:text-gray-600 leading-relaxed mt-1">
                Stops just the IB Gateway + scheduler. The dashboard stays up, so you can resume right here — no desktop icon needed.
              </div>
              {pauseResult && (
                <div className={`mt-1.5 text-xs font-medium ${pauseResult.ok ? 'text-green-500' : 'text-red-400'}`}>
                  {pauseResult.ok ? '✅' : '❌'} {pauseResult.text}
                </div>
              )}
            </div>
            <button
              onClick={toggleTrading}
              disabled={pausing}
              className={`flex items-center gap-2 px-4 py-2 text-white text-sm font-medium rounded-lg transition-colors disabled:opacity-60 ${
                tradingPaused ? 'bg-green-600 hover:bg-green-500' : 'bg-yellow-600 hover:bg-yellow-500'}`}
            >
              {tradingPaused ? <Play size={14} /> : <Pause size={14} />}
              {pausing ? 'Working…' : (tradingPaused ? 'Resume Trading' : 'Pause Trading')}
            </button>
          </div>

          {/* B — Restart All */}
          <div className="flex items-start justify-between gap-4 pb-4 border-b border-gray-100 dark:border-gray-800">
            <div className="flex-1">
              <div className="text-sm font-medium text-gray-900 dark:text-white">Restart all containers</div>
              <div className="text-xs text-gray-500 dark:text-gray-600 leading-relaxed mt-1">
                A clean reboot of every container (no update/rebuild). This page will briefly disconnect and reload automatically (~30–60s).
              </div>
            </div>
            <button
              onClick={() => setShowRestartAllModal(true)}
              disabled={restartingAll}
              className="flex items-center gap-2 px-4 py-2 bg-blue-600 hover:bg-blue-500 text-white text-sm font-medium rounded-lg transition-colors disabled:opacity-60"
            >
              <RotateCw size={14} className={restartingAll ? 'animate-spin' : ''} />
              Restart All
            </button>
          </div>

          {/* C — Full Shutdown */}
          <div className="flex items-start justify-between gap-4">
            <div className="flex-1">
              <div className="text-sm font-medium text-gray-900 dark:text-white">Full shutdown</div>
              <div className="text-xs text-gray-500 dark:text-gray-600 leading-relaxed mt-1">
                Stops <span className="font-medium">everything</span>, including this dashboard. To bring it back, use the YRVI icon on the desktop.
              </div>
            </div>
            <button
              onClick={() => setShowShutdownModal(true)}
              className="flex items-center gap-2 px-4 py-2 bg-red-600 hover:bg-red-500 text-white text-sm font-medium rounded-lg transition-colors"
            >
              <Power size={14} />
              Shut Down
            </button>
          </div>

        </div>
      </Section>

      {/* Reconciler */}
      <Section title="History Reconciler" emoji="🔄">
        <div className="text-xs text-gray-500 dark:text-gray-400 leading-relaxed">
          Rebuild the weekly premium history from IBKR Flex XML — use this to recover weeks that
          were traded outside YRVI or lost during a volume wipe.
          Option sell proceeds are summed by week; stock P&amp;L is not included.{' '}
          <a
            href="https://github.com/controllinghand/you_rock_fund/blob/main/FAQ.md#q-how-do-i-export-a-flex-xml-from-ibkr-to-use-with-the-history-reconciler"
            target="_blank"
            rel="noreferrer"
            className="text-blue-500 hover:underline inline-flex items-center gap-0.5"
          >
            How-to guide <ExternalLink size={11} />
          </a>
        </div>

        {/* Mode tabs */}
        <div className="flex gap-2">
          <button
            type="button"
            onClick={() => { setReconMode('upload'); setReconPreview(null); setReconMsg(null) }}
            className={`text-xs px-3 py-1.5 rounded-md border font-medium inline-flex items-center gap-1.5 ${
              reconMode === 'upload'
                ? 'bg-blue-600 text-white border-blue-600'
                : 'border-gray-300 dark:border-gray-700 text-gray-700 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800'
            }`}
          >
            <Upload size={13} /> Paste / Upload XML
          </button>
          <button
            type="button"
            onClick={() => { setReconMode('flex'); setReconPreview(null); setReconMsg(null) }}
            className={`text-xs px-3 py-1.5 rounded-md border font-medium inline-flex items-center gap-1.5 ${
              reconMode === 'flex'
                ? 'bg-blue-600 text-white border-blue-600'
                : 'border-gray-300 dark:border-gray-700 text-gray-700 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800'
            }`}
          >
            <Download size={13} /> Fetch from IBKR
          </button>
        </div>

        {/* Optional date range */}
        <div className="flex gap-3 items-center">
          <div className="flex flex-col gap-0.5">
            <label className="text-xs text-gray-500">From (YYYY-MM-DD)</label>
            <input
              type="text"
              placeholder="2026-01-01"
              value={reconDateFrom}
              onChange={e => setReconDateFrom(e.target.value)}
              className="bg-gray-50 dark:bg-gray-950 border border-gray-300 dark:border-gray-700 rounded-md text-xs px-2.5 py-1.5 text-gray-900 dark:text-white font-mono w-36 focus:outline-none focus:border-blue-500"
            />
          </div>
          <div className="flex flex-col gap-0.5">
            <label className="text-xs text-gray-500">To (YYYY-MM-DD)</label>
            <input
              type="text"
              placeholder="2026-12-31"
              value={reconDateTo}
              onChange={e => setReconDateTo(e.target.value)}
              className="bg-gray-50 dark:bg-gray-950 border border-gray-300 dark:border-gray-700 rounded-md text-xs px-2.5 py-1.5 text-gray-900 dark:text-white font-mono w-36 focus:outline-none focus:border-blue-500"
            />
          </div>
          <div className="text-xs text-gray-400 dark:text-gray-600 mt-4">Leave blank to include all dates</div>
        </div>

        {/* XML textarea — upload mode only */}
        {reconMode === 'upload' && (
          <div>
            <label className="text-xs text-gray-500 block mb-1">Paste Flex XML</label>
            <textarea
              rows={6}
              placeholder={'<?xml version="1.0" ?>\n<FlexQueryResponse …>…</FlexQueryResponse>'}
              value={reconXml}
              onChange={e => setReconXml(e.target.value)}
              className="w-full bg-gray-50 dark:bg-gray-950 border border-gray-300 dark:border-gray-700 rounded-md text-xs px-3 py-2 text-gray-900 dark:text-white font-mono resize-y focus:outline-none focus:border-blue-500"
            />
            <button
              type="button"
              onClick={() => {
                // Safety net: if the browser still nudges the <main> scroll
                // when the native dialog opens/closes, snap it back. Reads
                // main.scrollTop (the real scroll container) — not window.
                const main = fileInputRef.current?.closest('main')
                const y = main ? main.scrollTop : 0
                const restore = () => {
                  if (main) main.scrollTop = y
                  window.removeEventListener('focus', restore)
                }
                window.addEventListener('focus', restore)
                fileInputRef.current?.click()
              }}
              className="mt-1.5 flex items-center gap-1.5 text-xs text-blue-500 hover:text-blue-400"
            >
              <Upload size={12} /> Or click to select a .xml file
            </button>
          </div>
        )}

        {reconMode === 'flex' && (
          <div className="text-xs text-gray-500 dark:text-gray-400 bg-blue-50 dark:bg-blue-950/30 border border-blue-200 dark:border-blue-900/50 rounded-lg px-3 py-2.5 leading-relaxed space-y-1.5">
            <div>
              Requires <strong>IBKR Flex Token</strong> and <strong>Flex Query ID</strong> to be set in the{' '}
              <a href="/secrets" className="text-blue-500 hover:underline">Secrets</a> page.
              Your query must include the <strong>Executions</strong> sub-type under Trades, XML format.
            </div>
            <div>
              <a
                href="https://github.com/controllinghand/you_rock_fund/blob/main/FAQ.md#q-how-do-i-set-up-automatic-reconciliation-via-the-ibkr-flex-web-service"
                target="_blank"
                rel="noreferrer"
                className="text-blue-500 hover:underline inline-flex items-center gap-0.5"
              >
                Step-by-step setup guide <ExternalLink size={11} />
              </a>
            </div>
          </div>
        )}

        {/* Preview result */}
        {reconPreview && (
          <div className="bg-gray-50 dark:bg-gray-950 border border-gray-200 dark:border-gray-800 rounded-lg p-4 space-y-3">
            <div className="flex items-center justify-between">
              <div className="text-sm font-medium text-gray-900 dark:text-white">Preview</div>
              <div className="text-xs text-gray-500">{reconPreview.fills_found} fills · {reconPreview.weeks_found} weeks · ${reconPreview.total_premium?.toLocaleString()}</div>
            </div>
            {reconPreview.weeks?.length > 0 ? (
              <table className="w-full text-xs">
                <thead>
                  <tr className="text-gray-500 border-b border-gray-200 dark:border-gray-800">
                    <th className="text-left pb-1.5">Week of</th>
                    <th className="text-right pb-1.5">Premium</th>
                  </tr>
                </thead>
                <tbody>
                  {reconPreview.weeks.map(w => (
                    <tr key={w.week_start} className="border-b border-gray-100 dark:border-gray-800/60">
                      <td className="py-1 font-mono text-gray-700 dark:text-gray-300">{w.week_start}</td>
                      <td className="py-1 text-right font-mono text-green-600 dark:text-green-400">
                        ${w.premium_collected?.toLocaleString()}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            ) : (
              <div className="text-xs text-gray-500">No option sell fills found in this XML / date range.</div>
            )}
          </div>
        )}

        {/* Status message */}
        {reconMsg && (
          <div className={`text-xs px-3 py-2 rounded-lg flex items-center gap-2 ${
            reconMsg.type === 'success'
              ? 'bg-green-900/20 border border-green-800 text-green-400'
              : 'bg-red-900/20 border border-red-800 text-red-400'
          }`}>
            {reconMsg.type === 'success' ? <CheckCircle size={13} /> : <AlertTriangle size={13} />}
            {reconMsg.text}
          </div>
        )}

        {/* Current weeks + manual entry */}
        <div className="border-t border-gray-200 dark:border-gray-800 pt-3 space-y-3">
          <div className="flex items-center justify-between">
            <div className="text-xs font-medium text-gray-700 dark:text-gray-300">Current ytd_tracker weeks</div>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={async () => {
                  try {
                    const r = await axios.get('/api/performance')
                    setYtdWeeks(r.data.weeks || [])
                  } catch { setYtdWeeks([]) }
                }}
                className="text-xs px-2 py-1 rounded border border-gray-300 dark:border-gray-700 text-gray-600 dark:text-gray-400 hover:bg-gray-100 dark:hover:bg-gray-800 inline-flex items-center gap-1"
              >
                <RefreshCw size={11} /> Load
              </button>
              <button
                type="button"
                onClick={() => setShowManual(s => !s)}
                className="text-xs px-2 py-1 rounded border border-blue-400 text-blue-500 hover:bg-blue-50 dark:hover:bg-blue-950/30 inline-flex items-center gap-1"
              >
                + Add week manually
              </button>
            </div>
          </div>

          {ytdWeeks !== null && (
            ytdWeeks.length === 0 ? (
              <div className="text-xs text-gray-400">No weeks in ytd_tracker.json</div>
            ) : (
              <table className="w-full text-xs">
                <thead>
                  <tr className="text-gray-500 border-b border-gray-200 dark:border-gray-800">
                    <th className="text-left pb-1">Week of</th>
                    <th className="text-right pb-1">Premium</th>
                    <th className="pb-1" />
                  </tr>
                </thead>
                <tbody>
                  {ytdWeeks.map(w => (
                    <tr key={w.week_start} className="border-b border-gray-100 dark:border-gray-800/60">
                      <td className="py-1 font-mono text-gray-700 dark:text-gray-300">{w.week_start}</td>
                      <td className="py-1 text-right font-mono text-green-600 dark:text-green-400">
                        ${(w.premium_collected ?? w.realized ?? 0).toLocaleString()}
                      </td>
                      <td className="py-1 text-right">
                        {confirmDelete === w.week_start ? (
                          <span className="inline-flex items-center gap-1.5">
                            <span className="text-[10px] text-gray-500">Remove?</span>
                            <button
                              type="button"
                              disabled={deleting}
                              onClick={async () => {
                                setDeleting(true)
                                try {
                                  await axios.delete(`/api/ytd/weeks/${w.week_start}`)
                                  const r = await axios.get('/api/performance')
                                  setYtdWeeks(r.data.weeks || [])
                                  setReconMsg({ type: 'success', text: `Removed week ${w.week_start}` })
                                } catch (e) {
                                  setReconMsg({ type: 'error', text: e?.response?.data?.detail || 'Delete failed' })
                                } finally {
                                  setDeleting(false)
                                  setConfirmDelete(null)
                                }
                              }}
                              className="text-[10px] px-1.5 py-0.5 rounded bg-red-600 hover:bg-red-500 text-white disabled:opacity-50 disabled:cursor-wait"
                            >
                              {deleting ? '…' : 'yes'}
                            </button>
                            <button
                              type="button"
                              disabled={deleting}
                              onClick={() => setConfirmDelete(null)}
                              className="text-[10px] px-1.5 py-0.5 rounded border border-gray-300 dark:border-gray-700 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
                            >
                              no
                            </button>
                          </span>
                        ) : (
                          <button
                            type="button"
                            onClick={() => setConfirmDelete(w.week_start)}
                            className="text-red-400 hover:text-red-600 text-[10px] px-1.5 py-0.5 rounded hover:bg-red-50 dark:hover:bg-red-950/30"
                          >
                            remove
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )
          )}

          {showManual && (
            <div className="bg-gray-50 dark:bg-gray-950 border border-gray-200 dark:border-gray-800 rounded-lg p-3 space-y-2">
              <div className="text-xs font-medium text-gray-700 dark:text-gray-300">Add / update a week</div>
              <div className="flex gap-2 items-end flex-wrap">
                <div className="flex flex-col gap-0.5">
                  <label className="text-[10px] text-gray-500">Week start (YYYY-MM-DD)</label>
                  <input
                    type="text"
                    placeholder="2026-04-20"
                    value={manualWeekStart}
                    onChange={e => setManualWeekStart(e.target.value)}
                    className="bg-white dark:bg-gray-900 border border-gray-300 dark:border-gray-700 rounded text-xs px-2 py-1.5 font-mono w-36 focus:outline-none focus:border-blue-500"
                  />
                </div>
                <div className="flex flex-col gap-0.5">
                  <label className="text-[10px] text-gray-500">Premium ($)</label>
                  <input
                    type="number"
                    placeholder="2498"
                    value={manualPremium}
                    onChange={e => setManualPremium(e.target.value)}
                    className="bg-white dark:bg-gray-900 border border-gray-300 dark:border-gray-700 rounded text-xs px-2 py-1.5 font-mono w-28 focus:outline-none focus:border-blue-500"
                  />
                </div>
                <button
                  type="button"
                  disabled={manualSaving || !manualWeekStart || !manualPremium}
                  onClick={async () => {
                    setManualSaving(true)
                    setReconMsg(null)
                    try {
                      await axios.post('/api/ytd/weeks', {
                        week_start: manualWeekStart,
                        premium_collected: parseFloat(manualPremium),
                      })
                      setManualWeekStart('')
                      setManualPremium('')
                      setReconMsg({ type: 'success', text: `Week ${manualWeekStart} saved` })
                      const r = await axios.get('/api/performance')
                      setYtdWeeks(r.data.weeks || [])
                    } catch (e) {
                      setReconMsg({ type: 'error', text: e?.response?.data?.detail || 'Save failed' })
                    } finally {
                      setManualSaving(false)
                    }
                  }}
                  className="text-xs px-3 py-1.5 rounded bg-blue-600 hover:bg-blue-700 text-white font-medium disabled:opacity-40 disabled:cursor-not-allowed"
                >
                  {manualSaving ? 'Saving…' : 'Save week'}
                </button>
              </div>
            </div>
          )}
        </div>

        {/* Action buttons */}
        <div className="flex gap-2 flex-wrap">
          <button
            type="button"
            disabled={reconRunning || (reconMode === 'upload' && !reconXml.trim())}
            onClick={async () => {
              setReconRunning(true)
              setReconPreview(null)
              setReconMsg(null)
              try {
                const body = { dry_run: true, date_from: reconDateFrom || undefined, date_to: reconDateTo || undefined }
                const url = reconMode === 'upload' ? '/api/reconcile/upload' : '/api/reconcile/flex'
                if (reconMode === 'upload') body.xml = reconXml
                const r = await axios.post(url, body)
                setReconPreview(r.data)
              } catch (e) {
                setReconMsg({ type: 'error', text: e?.response?.data?.detail || e.message || 'Preview failed' })
              } finally {
                setReconRunning(false)
              }
            }}
            className="text-xs px-3 py-1.5 rounded-md border border-gray-300 dark:border-gray-700 text-gray-700 dark:text-gray-300 hover:bg-gray-100 dark:hover:bg-gray-800 font-medium inline-flex items-center gap-1.5 disabled:opacity-40 disabled:cursor-not-allowed"
          >
            <RotateCw size={13} className={reconRunning ? 'animate-spin' : ''} />
            {reconRunning ? 'Parsing…' : 'Preview'}
          </button>

          {reconPreview && reconPreview.weeks_found > 0 && (
            <button
              type="button"
              disabled={reconCommitting}
              onClick={async () => {
                setReconCommitting(true)
                setReconMsg(null)
                try {
                  const r = await axios.post('/api/reconcile/commit', { weeks: reconPreview.weeks })
                  setReconMsg({ type: 'success', text: `Committed — ${r.data.weeks_found} weeks, $${r.data.total_premium?.toLocaleString()} total premium written to ytd_tracker.json` })
                  setReconPreview(null)
                } catch (e) {
                  setReconMsg({ type: 'error', text: e?.response?.data?.detail || e.message || 'Commit failed' })
                } finally {
                  setReconCommitting(false)
                }
              }}
              className="text-xs px-3 py-1.5 rounded-md bg-green-600 hover:bg-green-700 text-white font-medium inline-flex items-center gap-1.5 disabled:opacity-40 disabled:cursor-not-allowed"
            >
              <CheckCircle size={13} />
              {reconCommitting ? 'Saving…' : `Commit ${reconPreview.weeks_found} weeks`}
            </button>
          )}
        </div>
      </Section>

      {/* Shutdown overlay — covers page while stopping, then confirms offline */}
      {shuttingDown && (
        <div className="fixed inset-0 bg-black/90 flex flex-col items-center justify-center z-[100]">
          {systemOffline ? (
            <>
              <Power size={48} className="text-red-400 mb-5" />
              <h2 className="text-white text-2xl font-bold mb-2">YRVI is offline</h2>
              <p className="text-gray-400 text-sm">Restart from the YRVI icon on your desktop.</p>
            </>
          ) : (
            <>
              <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-red-400 mb-5" />
              <h2 className="text-white text-xl font-semibold mb-1">Shutting down YRVI…</h2>
              <p className="text-gray-500 text-sm">Stopping all containers</p>
            </>
          )}
        </div>
      )}

      {/* Restart-All overlay — covers page while all containers bounce, then reloads */}
      {restartingAll && (
        <div className="fixed inset-0 bg-black/90 flex flex-col items-center justify-center z-[100]">
          <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-blue-400 mb-5" />
          <h2 className="text-white text-xl font-semibold mb-1">Restarting YRVI…</h2>
          <p className="text-gray-500 text-sm">Bouncing all containers — this page will reload when it's back (~30–60s)</p>
        </div>
      )}

      {/* Restart-All Modal */}
      {showRestartAllModal && (
        <div
          className="fixed inset-0 bg-black/70 flex items-center justify-center z-50 p-4"
          onClick={e => e.target === e.currentTarget && !restartingAll && setShowRestartAllModal(false)}
        >
          <div className="bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-700 rounded-xl p-6 max-w-md w-full shadow-2xl">
            <div className="flex items-center gap-3 mb-4">
              <RotateCw size={22} className="text-blue-400" />
              <h3 className="text-lg font-bold text-gray-900 dark:text-white">Restart all containers</h3>
            </div>
            <p className="text-gray-600 dark:text-gray-300 text-sm mb-5">
              This bounces every container (a clean reboot — no update). The dashboard will disconnect briefly and reload itself when it's back.
              {tokenStatus?.trading_mode === 'live' && ' On live, the Gateway restart will trigger an IB Key approval on your phone.'}
            </p>
            <div className="flex gap-3">
              <button
                onClick={() => setShowRestartAllModal(false)}
                disabled={restartingAll}
                className="flex-1 px-4 py-2 bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 rounded-lg text-sm font-medium transition-colors disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                onClick={confirmRestartAll}
                disabled={restartingAll}
                className="flex-1 px-4 py-2 bg-blue-600 hover:bg-blue-500 text-white rounded-lg text-sm font-bold transition-colors disabled:opacity-60 disabled:cursor-wait"
              >
                {restartingAll ? 'Restarting…' : 'Confirm'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Shutdown Modal */}
      {showShutdownModal && (
        <div
          className="fixed inset-0 bg-black/70 flex items-center justify-center z-50 p-4"
          onClick={e => e.target === e.currentTarget && !shuttingDown && setShowShutdownModal(false)}
        >
          <div className="bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-700 rounded-xl p-6 max-w-md w-full shadow-2xl">
            <div className="flex items-center gap-3 mb-4">
              <Power size={22} className="text-red-400" />
              <h3 className="text-lg font-bold text-gray-900 dark:text-white">Shut Down YRVI</h3>
            </div>
            <p className="text-gray-600 dark:text-gray-300 text-sm mb-5">
              This will stop all YRVI containers. To restart, click the YRVI icon on your desktop.
            </p>
            <div className="flex gap-3">
              <button
                onClick={() => setShowShutdownModal(false)}
                disabled={shuttingDown}
                className="flex-1 px-4 py-2 bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 rounded-lg text-sm font-medium transition-colors disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                onClick={confirmShutdown}
                disabled={shuttingDown}
                className="flex-1 px-4 py-2 bg-red-600 hover:bg-red-500 text-white rounded-lg text-sm font-bold transition-colors disabled:opacity-60 disabled:cursor-wait"
              >
                {shuttingDown ? 'Shutting down…' : 'Confirm'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Trading Mode Modal */}
      {showModal && (
        <div
          className="fixed inset-0 bg-black/70 flex items-center justify-center z-50 p-4"
          onClick={e => e.target === e.currentTarget && setShowModal(false)}
        >
          <div className="bg-white dark:bg-gray-900 border border-gray-200 dark:border-gray-700 rounded-xl p-6 max-w-md w-full shadow-2xl">

            {/* ── Switch to Live ── */}
            {!isLive ? (
              <>
                <div className="flex items-center gap-3 mb-4">
                  <AlertTriangle size={22} className="text-red-400" />
                  <h3 className="text-lg font-bold text-gray-900 dark:text-white">Switch to Live Trading</h3>
                </div>

                {liveChecking && (
                  <div className="flex items-center gap-3 text-gray-500 text-sm py-6">
                    <div className="animate-spin rounded-full h-5 w-5 border-b-2 border-blue-500 shrink-0" />
                    Checking live credentials…
                  </div>
                )}

                {!liveChecking && liveReady === false && (
                  <>
                    <div className="bg-red-900/20 border border-red-800 rounded-lg p-4 mb-5">
                      <div className="text-red-400 font-medium text-sm mb-2">
                        ⚠️ Live credentials not configured
                      </div>
                      <div className="text-red-300 text-sm mb-3">
                        Add these to your .env file before switching:
                      </div>
                      <ul className="space-y-1 mb-3">
                        {liveMissing.map(v => (
                          <li key={v} className="text-red-300 text-sm font-mono">• {v}</li>
                        ))}
                      </ul>
                      <div className="text-red-400 text-xs">Then restart YRVI and try again.</div>
                    </div>
                    <button
                      onClick={() => setShowModal(false)}
                      className="w-full px-4 py-2 bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 rounded-lg text-sm font-medium transition-colors"
                    >
                      Close
                    </button>
                  </>
                )}

                {!liveChecking && liveReady === true && (
                  <>
                    <div className="bg-red-900/20 border border-red-800 rounded-lg p-4 mb-5">
                      <div className="text-red-400 font-medium text-sm mb-1">⚠️ Switching to LIVE trading</div>
                      <div className="text-red-300 text-sm">
                        Account: <span className="font-mono font-bold">{accountMasked}</span>
                        <br />Real money will be used!
                      </div>
                    </div>
                    <div className="mb-5">
                      <label className="text-gray-600 dark:text-gray-400 text-sm block mb-2">
                        Type <code className="text-yellow-500 dark:text-yellow-400 bg-gray-100 dark:bg-gray-800 px-1 py-0.5 rounded">CONFIRM</code> to proceed:
                      </label>
                      <input
                        autoFocus
                        type="text"
                        value={confirm}
                        onChange={e => setConfirm(e.target.value)}
                        onKeyDown={e => e.key === 'Enter' && confirm === 'CONFIRM' && switchMode()}
                        placeholder="CONFIRM"
                        className="w-full bg-gray-100 dark:bg-gray-800 border border-gray-300 dark:border-gray-700 text-gray-900 dark:text-white px-3 py-2.5 rounded-lg text-sm focus:outline-none focus:border-blue-600"
                      />
                    </div>
                    <div className="flex gap-3">
                      <button
                        onClick={() => { setShowModal(false); setConfirm('') }}
                        className="flex-1 px-4 py-2 bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 rounded-lg text-sm font-medium transition-colors"
                      >
                        Cancel
                      </button>
                      <button
                        onClick={switchMode}
                        disabled={confirm !== 'CONFIRM' || switching}
                        className="flex-1 px-4 py-2 bg-red-600 hover:bg-red-500 text-white rounded-lg text-sm font-bold transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                      >
                        {switching ? 'Switching…' : 'Switch to Live'}
                      </button>
                    </div>
                  </>
                )}
              </>
            ) : (
              /* ── Switch back to Paper ── */
              <>
                <div className="flex items-center gap-3 mb-4">
                  <AlertTriangle size={22} className="text-yellow-400" />
                  <h3 className="text-lg font-bold text-gray-900 dark:text-white">Switch to Paper Trading</h3>
                </div>
                <p className="text-gray-600 dark:text-gray-300 text-sm mb-5">
                  This will switch back to IBKR port 4004 (paper gateway). No real trades will be placed.
                </p>
                <div className="mb-5">
                  <label className="text-gray-600 dark:text-gray-400 text-sm block mb-2">
                    Type <code className="text-yellow-500 dark:text-yellow-400 bg-gray-100 dark:bg-gray-800 px-1 py-0.5 rounded">CONFIRM</code> to proceed:
                  </label>
                  <input
                    autoFocus
                    type="text"
                    value={confirm}
                    onChange={e => setConfirm(e.target.value)}
                    onKeyDown={e => e.key === 'Enter' && confirm === 'CONFIRM' && switchMode()}
                    placeholder="CONFIRM"
                    className="w-full bg-gray-100 dark:bg-gray-800 border border-gray-300 dark:border-gray-700 text-gray-900 dark:text-white px-3 py-2.5 rounded-lg text-sm focus:outline-none focus:border-blue-600"
                  />
                </div>
                <div className="flex gap-3">
                  <button
                    onClick={() => { setShowModal(false); setConfirm('') }}
                    className="flex-1 px-4 py-2 bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 rounded-lg text-sm font-medium transition-colors"
                  >
                    Cancel
                  </button>
                  <button
                    onClick={switchMode}
                    disabled={confirm !== 'CONFIRM' || switching}
                    className="flex-1 px-4 py-2 bg-blue-600 hover:bg-blue-500 text-white rounded-lg text-sm font-bold transition-colors disabled:opacity-40 disabled:cursor-not-allowed"
                  >
                    {switching ? 'Switching…' : 'Switch to Paper'}
                  </button>
                </div>
              </>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
