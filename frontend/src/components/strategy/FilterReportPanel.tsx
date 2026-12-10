import { useQuery } from '@tanstack/react-query'
import { ClipboardList } from 'lucide-react'
import api from '../../api/client'

interface Stats { count: number; wins: number; win_rate: number | null; total_pnl: number; avg_pnl: number | null }
interface Row {
  filter: string
  ran_on: number
  flagged: Stats
  unflagged: Stats
  suggestion: 'enforce' | 'keep logging' | 'keep in log mode'
  why: string
}
interface Report { filters: Row[]; min_flagged: number; modes: Record<string, string> }

const NAMES: Record<string, string> = {
  event: 'Economic releases', earnings: 'Earnings day', red_flag: 'Red-flag headlines',
  news_shock: 'Market news shock', spy_breadth: 'SPY / breadth',
}

const money = (v: number | null | undefined) =>
  v == null ? '—' : `${v >= 0 ? '+' : '−'}$${Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 0 })}`

function Cell({ s }: { s: Stats }) {
  if (!s.count) return <td className="py-1.5 px-2 text-gray-600">—</td>
  return (
    <td className="py-1.5 px-2 tabular-nums">
      {s.count} · {Math.round((s.win_rate ?? 0) * 100)}% win ·{' '}
      <span className={s.total_pnl >= 0 ? 'text-green-400' : 'text-red-400'}>{money(s.total_pnl)}</span>
    </td>
  )
}

export default function FilterReportPanel() {
  const { data } = useQuery({
    queryKey: ['filterReport'],
    queryFn: () => api.get<Report>('/news/filter-report').then((r) => r.data),
    refetchInterval: 300_000,
  })
  if (!data) return null

  return (
    <div>
      <div className="text-sm font-medium mb-1 flex items-center gap-2"><ClipboardList size={14} /> Entry filter report</div>
      <p className="text-xs text-gray-500 mb-3 leading-relaxed">
        Closed day trades each filter flagged, against the ones it didn&apos;t. A filter is worth enforcing when its
        flagged trades lose money and do worse than the rest, over at least {data.min_flagged} flagged trades.
      </p>
      {data.filters.length === 0 ? (
        <div className="text-xs text-gray-600">No closed day trades with filter data yet. It fills in as the bot trades.</div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-xs">
            <thead className="text-gray-500 text-left">
              <tr>
                <th className="py-1 px-2 font-normal">Filter</th>
                <th className="py-1 px-2 font-normal">Flagged</th>
                <th className="py-1 px-2 font-normal">Not flagged</th>
                <th className="py-1 px-2 font-normal">Suggestion</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-800 text-gray-300">
              {data.filters.map((r) => (
                <tr key={r.filter} title={r.why}>
                  <td className="py-1.5 px-2">
                    {NAMES[r.filter] ?? r.filter}
                    <span className="ml-1 text-gray-600">({data.modes[`${r.filter}_filter_mode`] ?? '?'})</span>
                  </td>
                  <Cell s={r.flagged} />
                  <Cell s={r.unflagged} />
                  <td className={`py-1.5 px-2 ${r.suggestion === 'enforce' ? 'text-yellow-300 font-medium' : 'text-gray-400'}`}>
                    {r.suggestion}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
