import api from './client'

export type MethodStatus = 'trading' | 'shadow' | 'starting' | 'halted' | 'off' | 'error'

export interface Expected {
  source: string
  cagr_pct: number | null
  sharpe: number | null
  max_dd_pct: number | null
  note?: string
}

export interface RecordStats {
  days: number
  total_pct: number | null
  last_pct: number | null
  max_dd_pct: number | null
  best_pct: number | null
  worst_pct: number | null
  up_pct: number | null
  sharpe: number | null
  started: string | null
  last_day: string | null
}

export interface JournalSummary { trades: number; win_pct: number | null; total_pnl: number; avg_pnl: number | null }

export interface Method extends RecordStats {
  id: string
  name: string
  family: string
  about: string
  kind: 'account' | 'shadow'
  status: MethodStatus
  status_note: string
  group: string
  returns: [string, number][]
  expected: Expected | null
  equity?: number | null
  today_pct?: number | null
  journal?: { all?: JournalSummary; last_30d?: JournalSummary }
  sleeves?: {
    weights: Record<string, number> | null
    vol_weight: number | null
    positions: { noise: Record<string, number>; vol_spy: Record<string, number>; momentum: { long: number; short: number } } | null
    momentum_planned: { long: number | null; short: number | null; fill_date: string | null } | null
    drawdown: number | null
    stop_drawdown: number | null
  }
  recording_since?: string | null
  holdings_asof?: string | null
  invested_pct?: number
  holdings?: { symbol: string; weight: number }[]
  n_holdings?: number
}

export interface Addon { name: string; detail: string; on: boolean; value: string }

export interface WalkForwardRow {
  id: string; name: string; passed: boolean; cagr_pct: number; sharpe: number; max_dd_pct: number; shadowed: boolean
}

export interface Progress {
  updated_at: string
  methods: Method[]
  benchmark: RecordStats & { id: string; name: string; returns: [string, number][] }
  addons: Addon[]
  research: {
    walk_forward: WalkForwardRow[]
    walk_forward_spy: { cagr_pct: number; sharpe: number; max_dd_pct: number }
    rejected: { name: string; tested: string; verdict: string }[]
  }
}

export const getProgress = (refresh = false) =>
  api.get<Progress>('/progress', { params: refresh ? { refresh: true } : {}, timeout: 60000 }).then((r) => r.data)
