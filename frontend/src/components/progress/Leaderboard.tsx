import { Fragment, useMemo, useState } from 'react'
import { ChevronDown, ChevronRight, ArrowUpDown } from 'lucide-react'
import type { Method, Progress } from '../../api/progress'
import { EvidenceBar, PctText, StatusBadge, fmtPct, spyOverSameDays } from './shared'

type SortKey = 'name' | 'days' | 'total' | 'vsSpy' | 'last' | 'dd' | 'expected'
type Row = Method & { vsSpy: number | null }

const TABS = ['All', 'Paper accounts', 'Classic strategies', 'Walk-forward passers'] as const

function value(r: Row, k: SortKey): number | string | null {
  switch (k) {
    case 'name': return r.name
    case 'days': return r.days
    case 'total': return r.total_pct
    case 'vsSpy': return r.vsSpy
    case 'last': return r.last_pct
    case 'dd': return r.max_dd_pct
    case 'expected': return r.expected?.cagr_pct ?? null
  }
}

function Details({ m }: { m: Row }) {
  const e = m.expected
  return (
    <div className="grid grid-cols-1 lg:grid-cols-3 gap-4 text-xs">
      <div className="space-y-2">
        <p className="text-gray-300 leading-relaxed">{m.about}</p>
        <p className="text-gray-500">{m.status_note}</p>
        {m.days > 0 && (
          <p className="text-gray-500 tabular-nums">
            Best day {fmtPct(m.best_pct)}, worst day {fmtPct(m.worst_pct)}, up on {m.up_pct}% of days
            {m.sharpe !== null && <>, Sharpe {m.sharpe.toFixed(2)}</>}.
          </p>
        )}
      </div>
      <div>
        <div className="text-gray-500 mb-1">What the research said to expect</div>
        {e ? (
          <div className="text-gray-300 space-y-0.5">
            {e.cagr_pct !== null && <div>Return {fmtPct(e.cagr_pct, 1)} a year</div>}
            {e.sharpe !== null && <div>Sharpe {e.sharpe.toFixed(2)}</div>}
            {e.max_dd_pct !== null && <div>Worst drop {fmtPct(e.max_dd_pct, 1)}</div>}
            {e.note && <div>{e.note}</div>}
            <div className="text-gray-600">{e.source}</div>
          </div>
        ) : <div className="text-gray-600">No research record.</div>}
      </div>
      <div>
        {m.holdings ? (
          <>
            <div className="text-gray-500 mb-1">
              {m.holdings_asof ? <>Holding from {m.holdings_asof} · {m.invested_pct}% invested, rest cash</> : 'No holdings decided yet'}
            </div>
            <div className="flex flex-wrap gap-1">
              {m.holdings.map((h) => (
                <span key={h.symbol} className="px-1.5 py-0.5 rounded bg-gray-800 text-gray-300 tabular-nums">
                  {h.symbol} <span className="text-gray-500">{(h.weight * 100).toFixed(h.weight < 0.1 ? 1 : 0)}%</span>
                </span>
              ))}
              {(m.n_holdings ?? 0) > m.holdings.length && <span className="text-gray-500">+{(m.n_holdings ?? 0) - m.holdings.length} more</span>}
            </div>
          </>
        ) : m.journal?.all ? (
          <div className="text-gray-300">
            <div className="text-gray-500 mb-1">Day-trade journal</div>
            {m.journal.all.trades} trades, {m.journal.all.win_pct}% won, average {m.journal.all.avg_pnl?.toFixed(2)} $/trade
          </div>
        ) : null}
      </div>
    </div>
  )
}

export default function Leaderboard({ data }: { data: Progress }) {
  const [tab, setTab] = useState<(typeof TABS)[number]>('All')
  const [sort, setSort] = useState<{ key: SortKey; desc: boolean }>({ key: 'total', desc: true })
  const [open, setOpen] = useState<string | null>(null)

  const spy = useMemo(() => new Map(data.benchmark.returns), [data])
  const rows: Row[] = useMemo(() => data.methods.map((m) => {
    const s = spyOverSameDays(m.returns, spy)
    return { ...m, vsSpy: s === null || m.total_pct === null ? null : m.total_pct - s }
  }), [data, spy])

  const shown = useMemo(() => {
    const list = rows.filter((r) => tab === 'All' || r.group === tab)
    return [...list].sort((a, b) => {
      const va = value(a, sort.key), vb = value(b, sort.key)
      if (va === null && vb === null) return 0
      if (va === null) return 1          // no record yet sorts last either way
      if (vb === null) return -1
      const c = typeof va === 'string' ? va.localeCompare(vb as string) : (va as number) - (vb as number)
      return sort.desc ? -c : c
    })
  }, [rows, tab, sort])

  const Th = ({ k, children, className = '' }: { k: SortKey; children: React.ReactNode; className?: string }) => (
    <th className={`px-3 py-2 font-medium ${className}`} aria-sort={sort.key === k ? (sort.desc ? 'descending' : 'ascending') : 'none'}>
      <button className={`inline-flex items-center gap-1 hover:text-gray-200 ${sort.key === k ? 'text-gray-200' : ''}`}
        onClick={() => setSort((s) => ({ key: k, desc: s.key === k ? !s.desc : k !== 'name' }))}>
        {children}<ArrowUpDown size={11} aria-hidden />
      </button>
    </th>
  )

  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800">
      <div className="px-4 py-3 border-b border-gray-800 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-gray-100">Every method</h2>
          <p className="text-xs text-gray-500">"vs SPY" is the method's total minus SPY's over exactly the same days. Click a row for details.</p>
        </div>
        <div className="flex flex-wrap gap-1 text-xs" role="tablist">
          {TABS.map((t) => (
            <button key={t} role="tab" aria-selected={tab === t} onClick={() => setTab(t)}
              className={`px-2.5 py-1 rounded-md ${tab === t ? 'bg-blue-600 text-white' : 'text-gray-400 hover:bg-gray-800'}`}>
              {t} <span className="opacity-60">{t === 'All' ? rows.length : rows.filter((r) => r.group === t).length}</span>
            </button>
          ))}
        </div>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-xs text-gray-500 border-b border-gray-800 text-left">
              <th className="w-8" />
              <Th k="name">Method</Th>
              <th className="px-3 py-2 font-medium">Status</th>
              <Th k="days">Record</Th>
              <Th k="total" className="text-right">Total</Th>
              <Th k="vsSpy" className="text-right">vs SPY</Th>
              <Th k="last" className="text-right">Last day</Th>
              <Th k="dd" className="text-right">Worst drop</Th>
              <Th k="expected" className="text-right">Expected/yr</Th>
            </tr>
          </thead>
          <tbody>
            {shown.map((m) => {
              const isOpen = open === m.id
              return (
                <Fragment key={m.id}>
                  <tr onClick={() => setOpen(isOpen ? null : m.id)}
                    className={`border-b border-gray-800/70 cursor-pointer hover:bg-gray-800/40 ${isOpen ? 'bg-gray-800/30' : ''}`}>
                    <td className="pl-3 text-gray-500">{isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}</td>
                    <td className="px-3 py-2.5">
                      <div className="font-medium text-gray-100">{m.name}</div>
                      <div className="text-xs text-gray-500">{m.family}{m.kind === 'account' ? ' · paper account' : ''}</div>
                    </td>
                    <td className="px-3 py-2.5"><StatusBadge status={m.status} title={m.status_note} /></td>
                    <td className="px-3 py-2.5"><EvidenceBar days={m.days} /></td>
                    <td className="px-3 py-2.5 text-right"><PctText v={m.total_pct} /></td>
                    <td className="px-3 py-2.5 text-right"><PctText v={m.vsSpy} /></td>
                    <td className="px-3 py-2.5 text-right"><PctText v={m.last_pct} /></td>
                    <td className="px-3 py-2.5 text-right tabular-nums text-gray-300">{fmtPct(m.max_dd_pct)}</td>
                    <td className="px-3 py-2.5 text-right tabular-nums text-gray-300"
                      title={m.expected ? `${m.expected.source}${m.expected.sharpe !== null ? `, Sharpe ${m.expected.sharpe}` : ''}` : undefined}>
                      {m.expected?.cagr_pct !== null && m.expected?.cagr_pct !== undefined ? fmtPct(m.expected.cagr_pct, 1) : m.expected?.note ? 'loses' : '—'}
                    </td>
                  </tr>
                  {isOpen && (
                    <tr className="border-b border-gray-800 bg-gray-950/40">
                      <td />
                      <td colSpan={8} className="px-3 py-4"><Details m={m} /></td>
                    </tr>
                  )}
                </Fragment>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}
