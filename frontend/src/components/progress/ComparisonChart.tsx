import { useMemo, useState } from 'react'
import { CartesianGrid, Line, LineChart, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import dayjs from 'dayjs'
import type { Progress } from '../../api/progress'
import { MAX_SERIES, SERIES_COLORS, cumulative, fmtPct } from './shared'

type Series = { id: string; name: string; group: string; returns: [string, number][] }

const RANGES = [
  { key: 'shadow', label: 'Shadow test period' },
  { key: '30', label: '30 days' },
  { key: '90', label: '90 days' },
  { key: '182', label: '6 months' },
  { key: '365', label: '1 year' },
] as const
type RangeKey = (typeof RANGES)[number]['key']

const INK = { primary: '#efefef', secondary: '#9c9c9c', grid: '#1f2937', axis: '#374151' }

function ChartTooltip({ active, payload, label, names }: any) {
  if (!active || !payload?.length) return null
  const rows = [...payload].filter((p: any) => p.value !== null && p.value !== undefined).sort((a: any, b: any) => b.value - a.value)
  return (
    <div className="bg-gray-950 border border-gray-700 rounded-lg px-3 py-2 text-xs shadow-xl">
      <div className="text-gray-400 mb-1.5">{dayjs(label).format('ddd MMM D, YYYY')}</div>
      {rows.map((p: any) => (
        <div key={p.dataKey} className="flex items-center gap-2 py-0.5">
          <span className="w-3 h-[2px] rounded" style={{ background: p.stroke }} />
          <span className="font-semibold text-gray-100 tabular-nums w-16 text-right">{fmtPct(p.value)}</span>
          <span className="text-gray-400">{names[p.dataKey]}</span>
        </div>
      ))}
    </div>
  )
}

export default function ComparisonChart({ data, fetching }: { data: Progress; fetching: boolean }) {
  const series: Series[] = useMemo(() => [
    ...data.methods.filter((m) => m.kind === 'account').map((m) => ({ id: m.id, name: m.name, group: 'Paper accounts', returns: m.returns })),
    { id: 'spy', name: 'SPY (benchmark)', group: 'Paper accounts', returns: data.benchmark.returns },
    ...data.methods.filter((m) => m.kind === 'shadow').map((m) => ({ id: m.id, name: m.name, group: m.group, returns: m.returns })),
  ], [data])
  const byId = useMemo(() => Object.fromEntries(series.map((s) => [s.id, s])), [series])

  // color follows the series: a slot is taken when it is picked and kept until it is dropped
  const [slots, setSlots] = useState<Record<string, number>>({ bot: 0, blend: 1, spy: 2 })
  const [range, setRange] = useState<RangeKey>('90')

  const toggle = (id: string) => setSlots((cur) => {
    if (id in cur) { const { [id]: _, ...rest } = cur; return rest }
    const used = new Set(Object.values(cur))
    const free = SERIES_COLORS.findIndex((_, i) => !used.has(i))
    return free === -1 ? cur : { ...cur, [id]: free }
  })

  const latest = useMemo(() => series.reduce((m, s) => (s.returns.length && s.returns[s.returns.length - 1][0] > m ? s.returns[s.returns.length - 1][0] : m), ''), [series])
  const from = useMemo(() => {
    if (range === 'shadow') {
      const starts = data.methods.filter((m) => m.kind === 'shadow' && m.returns.length).map((m) => m.returns[0][0])
      return starts.length ? starts.sort()[0] : latest
    }
    return dayjs(latest || undefined).subtract(Number(range), 'day').format('YYYY-MM-DD')
  }, [range, latest, data])

  const selected = Object.keys(slots).filter((id) => byId[id])
  const { rows, lastIndex } = useMemo(() => {
    const curves = Object.fromEntries(selected.map((id) => [id, new Map(cumulative(byId[id].returns, from))]))
    const dates = Array.from(new Set(selected.flatMap((id) => Array.from(curves[id].keys())))).sort()
    const rows = dates.map((d) => {
      const row: Record<string, string | number | null> = { date: d }
      for (const id of selected) row[id] = curves[id].get(d) ?? null
      return row
    })
    const lastIndex: Record<string, number> = {}
    for (const id of selected) rows.forEach((r, i) => { if (r[id] !== null) lastIndex[id] = i })
    return { rows, lastIndex }
  }, [selected.join(','), from, byId])

  const names = Object.fromEntries(series.map((s) => [s.id, s.name]))
  const label = selected.length <= 4   // direct labels only while they stay readable
  const groups = Array.from(new Set(series.map((s) => s.group)))

  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800 p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="text-sm font-semibold text-gray-100">Growth compared</h2>
          <p className="text-xs text-gray-500">Each line starts at 0% on its first day in the range (or the range start). Pick up to {MAX_SERIES}.</p>
        </div>
        <div className="flex rounded-lg border border-gray-700 overflow-hidden text-xs" role="group" aria-label="Date range">
          {RANGES.map((r) => (
            <button key={r.key} onClick={() => setRange(r.key)}
              className={`px-3 py-1.5 ${range === r.key ? 'bg-gray-700 text-white font-medium' : 'text-gray-400 hover:bg-gray-800'}`}>
              {r.label}
            </button>
          ))}
        </div>
      </div>

      <div className="space-y-1.5">
        {groups.map((g) => (
          <div key={g} className="flex items-start gap-1.5">
            <span className="text-[11px] text-gray-500 w-36 shrink-0 pt-1.5">{g}</span>
            <div className="flex flex-wrap gap-1.5">
            {series.filter((s) => s.group === g).map((s) => {
              const on = s.id in slots
              const empty = s.returns.length === 0
              const full = !on && Object.keys(slots).length >= MAX_SERIES
              return (
                <button key={s.id} onClick={() => toggle(s.id)} disabled={empty || full} aria-pressed={on}
                  title={empty ? 'No scored days yet' : full ? `At most ${MAX_SERIES} lines at once` : undefined}
                  className={`inline-flex items-center gap-1.5 px-2 py-1 rounded-md border text-xs transition-colors ${
                    on ? 'border-gray-600 bg-gray-800 text-gray-100' : 'border-gray-800 text-gray-400 hover:border-gray-600'
                  } disabled:opacity-40 disabled:cursor-not-allowed`}>
                  <span className="w-3 h-[2px] rounded" style={{ background: on ? SERIES_COLORS[slots[s.id]] : '#4b5563' }} />
                  {s.name}
                </button>
              )
            })}
            </div>
          </div>
        ))}
      </div>

      <div className={`h-80 transition-opacity ${fetching ? 'opacity-60' : ''}`}>
        {rows.length === 0 ? (
          <div className="h-full flex items-center justify-center text-sm text-gray-500">No data in this range yet</div>
        ) : (
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={rows} margin={{ top: 8, right: label ? 120 : 16, bottom: 0, left: 0 }}>
              <CartesianGrid stroke={INK.grid} vertical={false} />
              <XAxis dataKey="date" tickFormatter={(d) => dayjs(d).format('MMM D')} stroke={INK.axis}
                tick={{ fill: INK.secondary, fontSize: 11 }} tickLine={false} minTickGap={32} />
              <YAxis tickFormatter={(v) => `${v > 0 ? '+' : ''}${Number(v).toFixed(Math.abs(v) < 2 ? 1 : 0)}%`} stroke={INK.axis}
                tick={{ fill: INK.secondary, fontSize: 11 }} tickLine={false} axisLine={false} width={52} />
              <ReferenceLine y={0} stroke="#4b5563" />
              <Tooltip content={<ChartTooltip names={names} />} cursor={{ stroke: '#6b7280', strokeWidth: 1 }} />
              {selected.map((id) => (
                <Line key={id} type="monotone" dataKey={id} stroke={SERIES_COLORS[slots[id]]} strokeWidth={2}
                  dot={false} activeDot={{ r: 4, stroke: '#111827', strokeWidth: 2 }} connectNulls isAnimationActive={false}
                  label={label ? (p: any) => (p.index === lastIndex[id]
                    ? <text x={p.x + 6} y={p.y} dy={4} fill={INK.primary} fontSize={11}>{names[id]}</text>
                    : <g />) : undefined} />
              ))}
            </LineChart>
          </ResponsiveContainer>
        )}
      </div>
      <p className="text-[11px] text-gray-600">
        Paper accounts: Alpaca's daily account history (fills and costs included). Shadow strategies: recorded each evening with 5 bp per side, no orders sent.
        SPY: close to close. A few weeks of any of these is mostly luck.
      </p>
    </div>
  )
}
