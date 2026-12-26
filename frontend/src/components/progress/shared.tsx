import { CheckCircle2, Eye, Loader2, OctagonX, PauseCircle, AlertTriangle } from 'lucide-react'
import type { MethodStatus } from '../../api/progress'

/** Categorical series colors (dark steps), validated on the card surface #111827: assign by slot, never cycle. */
export const SERIES_COLORS = ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b', '#0aac23', '#9887ef', '#eb6263']
export const MAX_SERIES = SERIES_COLORS.length

/** About six months of sessions: before this a record says little about skill. */
export const EVIDENCE_DAYS = 126

export function fmtPct(v: number | null | undefined, digits = 2, sign = true): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—'
  return `${sign && v > 0 ? '+' : ''}${v.toFixed(digits)}%`
}

export function fmtMoney(v: number | null | undefined, digits = 0): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—'
  const s = Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })
  return `${v < 0 ? '-' : ''}$${s}`
}

/** A signed percentage in text ink, with a small up/down glyph so sign never relies on color alone. */
export function PctText({ v, digits = 2, className = '' }: { v: number | null | undefined; digits?: number; className?: string }) {
  if (v === null || v === undefined || !Number.isFinite(v)) return <span className={`text-gray-600 ${className}`}>—</span>
  const tone = v > 0 ? 'text-green-400' : v < 0 ? 'text-red-400' : 'text-gray-400'
  return (
    <span className={`tabular-nums ${tone} ${className}`}>
      <span aria-hidden className="text-[0.7em] mr-0.5">{v > 0 ? '▲' : v < 0 ? '▼' : ''}</span>
      {fmtPct(v, digits)}
    </span>
  )
}

const STATUS: Record<MethodStatus, { label: string; cls: string; Icon: typeof CheckCircle2 }> = {
  trading:  { label: 'Trading',  cls: 'bg-green-950/60 text-green-300 border-green-900', Icon: CheckCircle2 },
  shadow:   { label: 'Shadow',   cls: 'bg-blue-950/50 text-blue-300 border-blue-900',   Icon: Eye },
  starting: { label: 'Starting', cls: 'bg-amber-950/50 text-amber-300 border-amber-900', Icon: Loader2 },
  halted:   { label: 'Halted',   cls: 'bg-red-950/60 text-red-300 border-red-900',      Icon: OctagonX },
  off:      { label: 'Off',      cls: 'bg-gray-800 text-gray-400 border-gray-700',      Icon: PauseCircle },
  error:    { label: 'Error',    cls: 'bg-red-950/60 text-red-300 border-red-900',      Icon: AlertTriangle },
}

export function StatusBadge({ status, title }: { status: MethodStatus; title?: string }) {
  const s = STATUS[status] ?? STATUS.off
  return (
    <span title={title} className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-xs font-medium ${s.cls}`}>
      <s.Icon size={12} aria-hidden />
      {s.label}
    </span>
  )
}

/** How much of a ~6-month record exists yet. */
export function EvidenceBar({ days }: { days: number }) {
  const pct = Math.min(100, (days / EVIDENCE_DAYS) * 100)
  const label = days >= EVIDENCE_DAYS ? 'enough to judge' : days === 0 ? 'not started' : `${days} of ~${EVIDENCE_DAYS} days`
  return (
    <div className="min-w-[7rem]" title={`A record needs about ${EVIDENCE_DAYS} trading days (6 months) before it says much about skill.`}>
      <div className="h-1.5 rounded-full bg-gray-800 overflow-hidden">
        <div className="h-full rounded-full bg-blue-500" style={{ width: `${pct}%` }} />
      </div>
      <div className="text-[11px] text-gray-500 mt-1">{label}</div>
    </div>
  )
}

/** Growth of the daily returns from `from` (inclusive), as cumulative percent by date. */
export function cumulative(returns: [string, number][], from?: string): [string, number][] {
  let g = 1
  const out: [string, number][] = []
  for (const [d, r] of returns) {
    if (from && d < from) continue
    g *= 1 + r
    out.push([d, (g - 1) * 100])
  }
  return out
}

/** SPY's total over exactly the days a method has a record for, so the two compare like for like. */
export function spyOverSameDays(method: [string, number][], spy: Map<string, number>): number | null {
  if (method.length === 0) return null
  let g = 1
  let n = 0
  for (const [d] of method) {
    const r = spy.get(d)
    if (r !== undefined) { g *= 1 + r; n++ }
  }
  return n ? (g - 1) * 100 : null
}
