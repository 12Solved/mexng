import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { cn } from '@/lib/utils'
import { streamStats } from '../services/dashboardServices.ts'
import type { PollerStatus, RecentError, RecentRun, Stats, StatsPeriodPreset } from '../types/stats.ts'
import { RUN_STATE_BADGE } from '../lib/runState.ts'
import type { RunState } from '../types/workflowRun.ts'
import {
  EnvelopeIcon,
  CheckCircleIcon,
  XCircleIcon,
  ChevronDownIcon,
} from '@heroicons/react/24/outline'
import { WorkflowIcon } from '../assets/icons'


const PERIOD_TABS: { id: StatsPeriodPreset; label: string }[] = [
  { id: 'last_24h', label: 'Last 24H' },
  { id: 'last_7d', label: 'Last 7 days' },
  { id: 'last_28d', label: 'Last 28 days' },
  { id: 'all', label: 'All time' },
]

const RUN_FILTERS: { id: RunState | null; label: string }[] = [
  { id: null, label: 'All' },
  { id: 'success', label: 'Success' },
  { id: 'failed', label: 'Failed' },
  { id: 're_run', label: 'Queued' },
  { id: 'skipped', label: 'Skipped' },
]

// Running is left out: only one workflow runs at a time, and it shows in Recent runs.
const RUN_COUNTS: { state: Exclude<RunState, 'running'>; label: string; className: string; barClass: string }[] = [
  { state: 'success', label: 'success', className: 'text-xl font-bold text-green-600 dark:text-green-400', barClass: 'bg-green-500 dark:bg-green-400' },
  { state: 'failed', label: 'failed', className: 'text-lg font-bold text-red-600 dark:text-red-400', barClass: 'bg-red-500 dark:bg-red-400' },
  // Bar colors follow RUN_STATE_BADGE (re_run is blue there).
  { state: 're_run', label: 'queued', className: 'text-base font-semibold text-[var(--foreground)]', barClass: 'bg-blue-500 dark:bg-blue-400' },
  { state: 'skipped', label: 'skipped', className: 'text-base font-semibold text-[var(--foreground)]', barClass: 'bg-slate-400 dark:bg-slate-500' },
]

// Rows shown before "Show more"; the backend sends more than this.
const RECENT_RUNS_COLLAPSED = 5

const DATE_TIME_OPT: Intl.DateTimeFormatOptions = { dateStyle: 'medium', timeStyle: 'short' }

// 1,234 -> "1.2K", 3,400,000 -> "3.4M"; under 1,000 stays exact.
const COMPACT = new Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 })

const TILE = 'flex flex-col gap-1 px-4 py-3.5 bg-[var(--card)]'
const TILE_VALUE = 'text-2xl font-bold tabular-nums'
const TILE_LABEL = 'text-[11px] font-semibold uppercase tracking-wider text-[var(--muted-foreground)]'
const PILL =
  'inline-flex items-baseline gap-1.5 rounded-full border border-[var(--border)] bg-[var(--card)] px-3 py-1 text-xs text-[var(--muted-foreground)] hover:text-[var(--foreground)]'
const ROW_ICON_LINK =
  'shrink-0 p-1 rounded text-[var(--muted-foreground)] hover:text-[var(--foreground)] hover:bg-slate-200 dark:hover:bg-slate-700'


interface Snapshot {
  stats: Stats
  // Time the message arrived; "x ago" labels are computed against it.
  receivedAt: number
  // Keys of rows that are new or changed state since the previous message, so only they flash.
  // Empty on the first message and right after a filter switch: those rows are only newly listed.
  newRunKeys: Set<string>
}


// State is part of the key so a state change counts as new and replays the highlight.
function runKey(run: RecentRun): string {
  return `${run.id}-${run.state}`
}

// "start – end"; just "end" when start is missing; '' if end is missing or unparsable.
function formatRange(startIso: string | null, endIso: string | null): string {
  const e = endIso ? Date.parse(endIso) : NaN
  if (Number.isNaN(e)) return ''
  const end = new Date(e).toLocaleString(undefined, DATE_TIME_OPT)
  const s = startIso ? Date.parse(startIso) : NaN
  return Number.isNaN(s) ? end : `${new Date(s).toLocaleString(undefined, DATE_TIME_OPT)} – ${end}`
}

function timeAgo(iso: string | null, now: number): string {
  if (!iso) return '—'
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return '—'
  const secs = Math.max(0, Math.round((now - t) / 1000))
  if (secs < 60) return `${secs}s ago`
  const mins = Math.floor(secs / 60)
  if (mins < 60) return `${mins}m ago`
  const hours = Math.floor(mins / 60)
  if (hours < 24) return `${hours}h ago`
  return `${Math.floor(hours / 24)}d ago`
}

// Most specific logs view available: the error's run, else its email, else every log with its event type.
function errorLogsPath(err: RecentError): string {
  if (err.run_id != null) return `/logs?run_id=${err.run_id}`
  if (err.email_id != null) return `/logs?email_id=${err.email_id}`
  return `/logs?${new URLSearchParams({ q: `event:${err.event_type}` })}`
}


export default function DashboardPage() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [period, setPeriod] = useState<StatsPeriodPreset>('last_24h')
  const [connectionLost, setConnectionLost] = useState(false)
  const [runsExpanded, setRunsExpanded] = useState(false)
  const [runsFilter, setRunsFilter] = useState<RunState | null>(null)

  useEffect(() => {
    let cancelled = false
    const cleanup = streamStats(
      period,
      runsFilter,
      (data) => {
        if (cancelled) return
        const receivedAt = Date.now()
        setSnapshot((prev) => {
          const sameList = prev !== null && prev.stats.recent_runs_state === data.recent_runs_state
          const prevKeys = new Set(prev?.stats.recent_runs.map(runKey))
          const newRunKeys = new Set(sameList ? data.recent_runs.map(runKey).filter((k) => !prevKeys.has(k)) : [])
          return { stats: data, receivedAt, newRunKeys }
        })
        setConnectionLost(false)
      },
      // EventSource keeps retrying on its own; the next message clears this flag.
      () => {
        if (cancelled) return
        setConnectionLost(true)
      },
    )
    return () => {
      cancelled = true
      cleanup()
    }
  }, [period, runsFilter])

  if (!snapshot) {
    return connectionLost ? (
      <div className="p-8 text-red-400 text-sm">Failed to load dashboard stats. Retrying…</div>
    ) : (
      <div className="p-8 text-[var(--muted-foreground)] text-sm">Loading dashboard…</div>
    )
  }

  const { stats, receivedAt, newRunKeys } = snapshot

  const staleness = stats.period.preset !== period
  const runsStaleness = stats.recent_runs_state !== runsFilter
  // An older backend doesn't send it yet.
  const errorsInPeriod = stats.errors_in_period ?? 0

  const renderRunRows = (runs: RecentRun[]) =>
    runs.map((run) => (
      <RecentRunRow
        key={runKey(run)}
        run={run}
        now={receivedAt}
        flash={newRunKeys.has(runKey(run))}
      />
    ))

  return (
    <div className="max-w-screen-2xl mx-auto px-6 py-6 space-y-6">
      <div>
        <h1 className="text-xl font-semibold text-[var(--foreground)]">
          Dashboard
          {connectionLost && (
            <span className="ml-2 text-xs font-normal text-red-500 dark:text-red-400">Connection lost, retrying…</span>
          )}
        </h1>
        {/* Age can't update while disconnected, so dim it. */}
        {stats.poller && (
          <div className={cn('transition-opacity', connectionLost && 'opacity-50')}>
            <PollerStatusLine poller={stats.poller} now={receivedAt} />
          </div>
        )}
        {stats.poller?.last_success_at && (
          <p
            className="text-xs text-[var(--muted-foreground)] mt-1 tabular-nums"
            title="Previous and last successful poll"
          >
            Polls: {formatRange(stats.poller.previous_success_at, stats.poller.last_success_at)}
          </p>
        )}
      </div>

      {/* The only period-scoped part of the page: the tabs sit on the panel they filter. */}
      <Card className="overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 px-4 py-2.5 border-b border-[var(--border)] bg-slate-100/70 dark:bg-slate-800/40">
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 min-w-0">
            <h2 className={TILE_LABEL}>In period</h2>
            <span className="text-xs text-[var(--muted-foreground)] tabular-nums">
              {stats.period.preset === 'all'
                ? 'Full history'
                : formatRange(stats.period.starts_at, stats.period.ends_at)}
            </span>
            {staleness && <span className="text-xs text-amber-600 dark:text-amber-400">Updating…</span>}
          </div>
          <div
            className="flex flex-wrap gap-1 p-1 rounded-lg bg-slate-200/80 dark:bg-slate-800/80 border border-slate-300/50 dark:border-slate-700/50"
            role="tablist"
            aria-label="Time range"
          >
            {PERIOD_TABS.map(({ id, label }) => (
              <button
                key={id}
                type="button"
                role="tab"
                aria-selected={period === id}
                onClick={() => setPeriod(id)}
                className={cn(
                  'px-3 py-1 rounded-md text-xs font-medium transition-colors',
                  period === id
                    ? 'bg-white dark:bg-slate-700 text-slate-900 dark:text-slate-100 shadow-sm'
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200',
                )}
              >
                {label}
              </button>
            ))}
          </div>
        </div>
        {/* gap-px over the border color draws the dividers, whichever way the tiles wrap. */}
        <div
          className={cn(
            'grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-px bg-[var(--border)] transition-opacity',
            staleness && 'opacity-60',
          )}
        >
          <Link to="/emails" className={cn(TILE, 'hover:bg-slate-50 dark:hover:bg-slate-800/40')}>
            <span className={TILE_LABEL}>Emails</span>
            <span className={cn(TILE_VALUE, 'text-[var(--foreground)]')}>
              <Count value={stats.emails.in_period} />
            </span>
            <span className="text-xs text-[var(--muted-foreground)]">
              {stats.period.preset === 'all' ? 'all time' : <><Count value={stats.emails.total} /> all time</>}
            </span>
          </Link>
          <RunsTile runs={stats.runs} />
          <div className={TILE}>
            <span className={TILE_LABEL}>Errors</span>
            <span
              className={cn(
                TILE_VALUE,
                errorsInPeriod > 0 ? 'text-red-500 dark:text-red-400' : 'text-[var(--foreground)]',
              )}
            >
              <Count value={errorsInPeriod} />
            </span>
            <span className="text-xs text-[var(--muted-foreground)]">ERROR-level logs</span>
          </div>
        </div>
      </Card>

      {/* Live: none of this follows the period tabs. */}
      <section className="space-y-3" aria-label="Recently">
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
          <h2 className={cn(TILE_LABEL, 'flex items-center gap-2')}>
            <span aria-hidden="true" className="h-2 w-2 rounded-full bg-green-500 dark:bg-green-400" />
            Recently
          </h2>
          <div className="flex flex-wrap gap-2">
            <Link to="/workflow" className={PILL}>
              Workflows
              <b className="text-sm text-[var(--foreground)] tabular-nums">{stats.workflows.enabled}</b>
              / {stats.workflows.total} enabled
            </Link>
            <Link to="/checkpoints" className={PILL}>
              Checkpoints
              <b className="text-sm text-[var(--foreground)] tabular-nums">{stats.checkpoints.ok}</b>
              ok
              {stats.checkpoints.missed > 0 && (
                <span className="text-amber-600 dark:text-amber-400">· {stats.checkpoints.missed} missed</span>
              )}
              {stats.checkpoints.never_seen > 0 && <span>· {stats.checkpoints.never_seen} never seen</span>}
            </Link>
          </div>
        </div>

        <div className="flex flex-wrap items-start gap-6">
          {/* Only dims while a new run filter loads. */}
          <Card className="flex-[3_1_560px] min-w-0">
            <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-2">
              <CardTitle className="text-sm font-medium">Recent runs</CardTitle>
              <div className="flex flex-wrap gap-1" role="tablist" aria-label="Run state filter">
                {RUN_FILTERS.map(({ id, label }) => (
                  <button
                    key={label}
                    type="button"
                    role="tab"
                    aria-selected={runsFilter === id}
                    onClick={() => setRunsFilter(id)}
                    className={cn(
                      'px-2 py-0.5 rounded text-[11px] font-medium transition-colors',
                      runsFilter === id
                        ? 'bg-slate-700 text-white dark:bg-slate-600'
                        : 'text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200 hover:bg-slate-100 dark:hover:bg-slate-800',
                    )}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </CardHeader>
            <CardContent className={cn('transition-opacity', runsStaleness && 'opacity-60')}>
              {stats.recent_runs.length === 0 ? (
                <p className="text-[var(--muted-foreground)] text-sm">
                  {stats.recent_runs_state
                    ? `No ${RUN_FILTERS.find((f) => f.id === stats.recent_runs_state)?.label.toLowerCase()} runs.`
                    : 'No runs yet.'}
                </p>
              ) : (
                <>
                  <ul className="divide-y divide-[var(--border)]">
                    {renderRunRows(stats.recent_runs.slice(0, RECENT_RUNS_COLLAPSED))}
                  </ul>
                  {/* Overflow rows stay mounted while collapsed so the height can animate:
                      grid rows 0fr -> 1fr gives a height transition without measuring. */}
                  <div
                    className={cn(
                      'grid transition-[grid-template-rows] duration-300 ease-out motion-reduce:transition-none',
                      runsExpanded ? 'grid-rows-[1fr]' : 'grid-rows-[0fr]',
                    )}
                  >
                    {/* Hidden rows shouldn't be tabbable or read out while collapsed. */}
                    <div className="overflow-hidden" inert={!runsExpanded}>
                      <ul className="divide-y divide-[var(--border)] border-t border-[var(--border)]">
                        {renderRunRows(stats.recent_runs.slice(RECENT_RUNS_COLLAPSED))}
                      </ul>
                    </div>
                  </div>
                  {stats.recent_runs.length > RECENT_RUNS_COLLAPSED && (
                    <button
                      type="button"
                      onClick={() => setRunsExpanded((v) => !v)}
                      className="mt-2 w-full flex items-center justify-center gap-1 text-xs text-[var(--muted-foreground)] hover:text-[var(--foreground)]"
                    >
                      {runsExpanded ? 'Show less' : `Show more (${stats.recent_runs.length - RECENT_RUNS_COLLAPSED})`}
                      <ChevronDownIcon className={cn('h-3.5 w-3.5', runsExpanded && 'rotate-180')} />
                    </button>
                  )}
                </>
              )}
            </CardContent>
          </Card>

          <Card className="flex-[2_1_380px] min-w-0">
            <CardHeader>
              <CardTitle className="text-sm font-medium">Recent errors</CardTitle>
            </CardHeader>
            <CardContent>
              {stats.recent_errors.length === 0 ? (
                <p className="text-[var(--muted-foreground)] text-sm">No errors.</p>
              ) : (
                <ul className="divide-y divide-[var(--border)]">
                  {stats.recent_errors.map((err) => (
                    <ErrorRow key={err.id} err={err} now={receivedAt} />
                  ))}
                </ul>
              )}
            </CardContent>
          </Card>
        </div>
      </section>
    </div>
  )
}


// No staleness threshold on purpose; the reader judges the age.
function PollerStatusLine({ poller, now }: { poller: PollerStatus; now: number }) {
  // The exact times are on the "Polls:" line below.
  const { last_success_at: lastOk, failure } = poller
  if (failure) {
    return (
      <Link
        to={errorLogsPath(failure)}
        className="mt-1 flex items-center gap-1.5 text-xs text-red-500 dark:text-red-400 hover:underline"
        title="View related logs"
      >
        <XCircleIcon className="h-3.5 w-3.5 shrink-0" />
        <span className="truncate">
          Last poll failed <span className="tabular-nums">{timeAgo(failure.created_at, now)}</span>: {failure.message ?? failure.event_type}
        </span>
      </Link>
    )
  }

  return (
    <p className="mt-1 flex items-center gap-1.5 text-xs text-[var(--muted-foreground)]">
      {lastOk ? (
        <>
          <CheckCircleIcon className="h-3.5 w-3.5 shrink-0 text-green-500 dark:text-green-400" />
          <span className="tabular-nums">
            Last poll {timeAgo(lastOk, now)}
            {poller.new_emails != null && ` · ${poller.new_emails} new`}
          </span>
        </>
      ) : (
        'No polls yet'
      )}
    </p>
  )
}

// Shorthand number with the exact value on hover.
function Count({ value }: { value: number }) {
  return value < 1000 ? <>{value}</> : <span title={value.toLocaleString()}>{COMPACT.format(value)}</span>
}

function RunsTile({ runs }: { runs: Stats['runs'] }) {
  const total = RUN_COUNTS.reduce((sum, c) => sum + runs[c.state], 0)
  const finished = runs.success + runs.failed
  // In the 2-column layout Runs goes first at full width, so Emails and Errors pair up below
  // and no empty cell shows the border color.
  return (
    <div className={cn(TILE, 'sm:col-span-2 sm:order-first lg:order-none gap-2')}>
      <div className="flex justify-between gap-2">
        <span className={TILE_LABEL}>Runs</span>
        {finished > 0 && (
          <span className="text-xs font-medium text-green-600 dark:text-green-400 tabular-nums">
            {/* Floor, so one failure never shows as 100%. */}
            {Math.floor((runs.success / finished) * 100)}% success
          </span>
        )}
      </div>
      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 text-sm text-[var(--muted-foreground)]">
        {RUN_COUNTS.map((c) => (
          <Link key={c.state} to={`/logs?run_state=${c.state}`} className="hover:text-[var(--foreground)]">
            <span className={cn('tabular-nums', c.className)}><Count value={runs[c.state]} /></span> {c.label}
          </Link>
        ))}
      </div>
      {total > 0 && (
        <div aria-hidden="true" className="flex h-1.5 overflow-hidden rounded-full bg-slate-200 dark:bg-slate-800">
          {RUN_COUNTS.map((c) => (
            <span key={c.state} className={c.barClass} style={{ width: `${(runs[c.state] / total) * 100}%` }} />
          ))}
        </div>
      )}
    </div>
  )
}

function RecentRunRow({ run, now, flash }: { run: RecentRun; now: number; flash: boolean }) {
  return (
    <li
      className={cn(
        'flex items-center gap-3 py-2 px-2 -mx-2 rounded-md text-sm hover:bg-slate-100 dark:hover:bg-slate-800/60',
        flash && 'run-flash',
      )}
    >
      {/* A real link (not a click handler on the li) so it's keyboard-reachable; the icon links sit beside it. */}
      <Link
        to={`/logs?run_id=${run.id}`}
        className="flex-1 min-w-0 flex items-center gap-3 rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
        title="View logs for this run"
      >
        <span
          className={cn(
            'shrink-0 w-16 text-center text-[11px] font-semibold px-2 py-0.5 rounded',
            RUN_STATE_BADGE[run.state],
          )}
        >
          {run.state === 're_run' ? 'queued' : run.state}
        </span>
        <span className="shrink-0 max-w-[40%] truncate font-medium text-[var(--foreground)]">{run.workflow_name}</span>
        <span className="flex-1 min-w-0 truncate text-[var(--muted-foreground)]">
          {run.email_subject ?? (run.email_id == null ? 'email deleted' : '(no subject)')}
        </span>
        <span
          className="shrink-0 text-xs tabular-nums text-[var(--muted-foreground)]"
          title={run.created_at ? `Created ${new Date(run.created_at).toLocaleString()}` : undefined}
        >
          {timeAgo(run.created_at, now)}
        </span>
      </Link>
      <RowIconLinks emailId={run.email_id} workflowId={run.workflow_id} />
    </li>
  )
}

function ErrorRow({ err, now }: { err: RecentError; now: number }) {
  return (
    <li className="flex items-center gap-3 py-2 px-2 -mx-2 rounded-md text-sm hover:bg-slate-100 dark:hover:bg-slate-800/60">
      <Link
        to={errorLogsPath(err)}
        className="flex-1 min-w-0 rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-400"
        title="View related logs"
      >
        <span className="flex gap-3">
          <span className="flex-1 min-w-0 truncate text-[var(--foreground)]">{err.message ?? '—'}</span>
          <span
            className="shrink-0 text-xs tabular-nums text-[var(--muted-foreground)]"
            title={err.created_at ? new Date(err.created_at).toLocaleString() : undefined}
          >
            {timeAgo(err.created_at, now)}
          </span>
        </span>
        <span className="block mt-0.5 truncate text-xs font-mono">
          {err.step && <span className="mr-2 text-[var(--muted-foreground)]">{err.step}</span>}
          <span className="text-red-500 dark:text-red-400">{err.event_type}</span>
        </span>
      </Link>
      <RowIconLinks emailId={err.email_id} workflowId={err.workflow_id} />
    </li>
  )
}

// Email + workflow shortcuts at the end of a row; a missing one leaves a gap so icons stay aligned across rows.
function RowIconLinks({ emailId, workflowId }: { emailId: number | null; workflowId: number | null }) {
  return (
    <span className="shrink-0 flex items-center">
      {emailId != null ? (
        <Link to={`/email/${emailId}`} className={ROW_ICON_LINK} title="Open email" aria-label="Open email">
          <EnvelopeIcon className="h-4 w-4" />
        </Link>
      ) : (
        <span className="w-6" />
      )}
      {workflowId != null ? (
        <Link to={`/workflow/${workflowId}`} className={ROW_ICON_LINK} title="Open workflow" aria-label="Open workflow">
          <WorkflowIcon size={16} />
        </Link>
      ) : (
        <span className="w-6" />
      )}
    </span>
  )
}
