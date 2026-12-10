import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { getMarketNews, type EconEvent, type Headline, type MarketNews } from '../../api/news'
import { Newspaper, RefreshCw, AlertTriangle, CalendarClock, ExternalLink } from 'lucide-react'
import dayjs from 'dayjs'

const TAG_LABELS: Record<string, string> = {
  fed_rates: 'Fed / rates', inflation: 'Inflation', jobs: 'Jobs', tariffs: 'Tariffs', geopolitics: 'Geopolitics',
  bank_stress: 'Banks', shutdown: 'Shutdown', recession: 'Recession',
  offering: 'Offering', bankruptcy: 'Bankruptcy', investigation: 'Investigation', delisting: 'Delisting',
  guidance_cut: 'Guidance cut', downgrade: 'Downgrade', fda_reject: 'FDA reject', halt: 'Halt', fraud: 'Fraud',
  earnings_beat: 'Beat', earnings_miss: 'Miss', guidance_raise: 'Guidance up', mna: 'M&A', upgrade: 'Upgrade',
  fda_approve: 'FDA approval', buyback: 'Buyback',
}
const RED = new Set(['offering', 'bankruptcy', 'investigation', 'delisting', 'guidance_cut', 'downgrade',
  'fda_reject', 'halt', 'fraud', 'earnings_miss', 'recession', 'bank_stress'])
const GREEN = new Set(['earnings_beat', 'guidance_raise', 'upgrade', 'fda_approve', 'buyback'])

const MODE_LABEL: Record<string, string> = { off: 'Off', log: 'Log only', enforce: 'Enforce' }
const FILTER_NAMES: Record<string, string> = {
  event_filter_mode: 'Releases', earnings_filter_mode: 'Earnings', red_flag_filter_mode: 'Red flags',
  news_shock_filter_mode: 'News shock', spy_breadth_filter_mode: 'SPY / breadth', news_bias_mode: 'News in bias',
}

function moodStyle(v: number | null | undefined) {
  if (v == null) return { chip: 'bg-gray-700 text-gray-300', label: 'No data' }
  if (v >= 0.3) return { chip: 'bg-green-900 text-green-300', label: 'Positive' }
  if (v >= 0.1) return { chip: 'bg-green-950 text-green-400', label: 'Leaning positive' }
  if (v <= -0.3) return { chip: 'bg-red-900 text-red-300', label: 'Negative' }
  if (v <= -0.1) return { chip: 'bg-red-950 text-red-400', label: 'Leaning negative' }
  return { chip: 'bg-gray-700 text-gray-200', label: 'Neutral' }
}

function countdown(ev: EconEvent): string {
  if (ev.active) return 'risk window now'
  const m = ev.minutes_until
  if (m < 0) return `${dayjs(ev.at).format('HH:mm')} (done)`
  if (m < 60) return `in ${m} min`
  if (m < 24 * 60) return `in ${Math.floor(m / 60)} h ${m % 60} min`
  return dayjs(ev.at).format('ddd D MMM, HH:mm')
}

function TagChip({ tag }: { tag: string }) {
  const cls = RED.has(tag) ? 'bg-red-950 text-red-300 border-red-900/60'
    : GREEN.has(tag) ? 'bg-green-950 text-green-300 border-green-900/60'
    : 'bg-blue-950 text-blue-300 border-blue-900/60'
  return <span className={`text-[10px] px-1.5 py-px rounded border ${cls}`}>{TAG_LABELS[tag] ?? tag}</span>
}

function HeadlineRow({ h }: { h: Headline }) {
  const color = h.score >= 0.15 ? 'text-green-400' : h.score <= -0.15 ? 'text-red-400' : 'text-gray-500'
  return (
    <li className="flex items-start gap-2 text-xs py-1">
      <span className={`w-10 shrink-0 text-right tabular-nums ${color}`}>{h.score >= 0 ? '+' : ''}{h.score.toFixed(2)}</span>
      <div className="flex-1 min-w-0">
        <div className="text-gray-200 leading-snug">
          {h.url ? (
            <a href={h.url} target="_blank" rel="noreferrer" className="hover:underline">
              {h.title} <ExternalLink size={10} className="inline text-gray-500" />
            </a>
          ) : h.title}
        </div>
        <div className="flex flex-wrap items-center gap-1 mt-0.5">
          <span className="text-[10px] text-gray-500">{h.source.replace('alpaca:', '')} · {dayjs.unix(h.published_at).format('HH:mm')}</span>
          {h.tags.map((t) => <TagChip key={t} tag={t} />)}
        </div>
      </div>
    </li>
  )
}

function Events({ data }: { data: MarketNews }) {
  const { today, upcoming, warning } = data.events
  const later = upcoming.filter((e) => !today.some((t) => t.at === e.at)).slice(0, 4)
  return (
    <div>
      <div className="text-xs text-gray-500 mb-1.5 flex items-center gap-1"><CalendarClock size={11} /> Economic releases</div>
      <ul className="space-y-1 text-xs">
        {today.length === 0 && <li className="text-gray-600">None today</li>}
        {today.map((e) => (
          <li key={e.at} className={`flex justify-between gap-2 ${e.active ? 'text-yellow-300' : 'text-gray-200'}`}>
            <span>Today: {e.name}</span><span className="shrink-0">{countdown(e)}</span>
          </li>
        ))}
        {later.map((e) => (
          <li key={e.at} className="flex justify-between gap-2 text-gray-400">
            <span>{e.name}</span><span className="shrink-0">{countdown(e)}</span>
          </li>
        ))}
      </ul>
      {warning && <div className="mt-1.5 text-[11px] text-yellow-400">{warning}</div>}
    </div>
  )
}

function Earnings({ data }: { data: MarketNews }) {
  const rows = data.earnings.slice(0, 10)
  return (
    <div>
      <div className="text-xs text-gray-500 mb-1.5">Earnings (held + picks, next 7 days)</div>
      {rows.length === 0 && <div className="text-xs text-gray-600">None</div>}
      <ul className="space-y-1 text-xs">
        {rows.map((r) => (
          <li key={r.ticker + r.at} className={`flex justify-between gap-2 ${r.today ? 'text-yellow-300' : 'text-gray-300'}`}>
            <span>
              <span className="font-semibold">{r.ticker}</span>
              {r.held && <span className="ml-1 text-[10px] text-blue-300">held</span>}
            </span>
            <span className="shrink-0 text-gray-400">
              {dayjs(r.at).format('ddd D MMM')} · {r.session}{r.estimate ? ' (est.)' : ''}
            </span>
          </li>
        ))}
      </ul>
    </div>
  )
}

export default function MarketNewsPanel() {
  const qc = useQueryClient()
  const { data, isError } = useQuery({ queryKey: ['marketNews'], queryFn: () => getMarketNews(), refetchInterval: 60_000 })
  const refresh = useMutation({
    mutationFn: () => getMarketNews(true),
    onSuccess: (d) => qc.setQueryData(['marketNews'], d),
  })

  if (isError) return null
  if (!data) return null
  const m = data.mood
  const style = moodStyle(m.score)
  const b = data.bias_news

  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800">
      <div className="px-4 py-3 border-b border-gray-800 flex items-center justify-between gap-3 flex-wrap">
        <div className="flex items-center gap-3">
          <span className="flex items-center gap-1.5 text-sm font-medium"><Newspaper size={14} /> Market news</span>
          <span className={`text-xs font-semibold px-2.5 py-1 rounded-full ${style.chip}`}
            title="Weighted mood of the last 6 hours of market and economy headlines (-1 to +1)">
            {style.label}{m.score != null && ` ${m.score >= 0 ? '+' : ''}${m.score.toFixed(2)}`}
          </span>
          {m.stale && <span className="text-[11px] text-gray-500">not updated in the last 15 min (runs 07:00–16:30 ET on weekdays)</span>}
        </div>
        <button
          onClick={() => refresh.mutate()}
          disabled={refresh.isPending}
          className="text-xs text-gray-400 hover:text-white flex items-center gap-1 disabled:opacity-50"
          title="Fetch the latest headlines now"
        >
          <RefreshCw size={12} className={refresh.isPending ? 'animate-spin' : ''} />
          {refresh.isPending ? 'Fetching…' : 'Refresh'}
        </button>
      </div>

      {m.shock && (
        <div className="mx-4 mt-3 px-3 py-2 rounded-lg bg-red-950 border border-red-800 text-xs text-red-200 flex items-center gap-2">
          <AlertTriangle size={14} className="shrink-0" />
          <span><strong>News shock:</strong> {m.shock_reason}. New long entries are flagged
            {data.modes.news_shock_filter_mode === 'enforce' ? ' and skipped.' : ' (log only, not skipped).'}</span>
        </div>
      )}

      <div className="p-4 grid grid-cols-1 lg:grid-cols-3 gap-5">
        <div className="lg:col-span-2">
          <div className="text-xs text-gray-500 mb-1">
            Headlines moving the mood · {m.headline_count ?? 0} in the last 6 h, {m.macro_count ?? 0} about the economy
            {m.updated_at ? ` · updated ${dayjs.unix(m.updated_at).format('HH:mm')}` : ''}
          </div>
          <ul className="divide-y divide-gray-800/60 max-h-80 overflow-y-auto pr-1">
            {data.headlines.length === 0 && <li className="text-xs text-gray-600 py-2">No headlines yet</li>}
            {data.headlines.map((h) => <HeadlineRow key={h.title} h={h} />)}
          </ul>
        </div>

        <div className="space-y-4">
          <Events data={data} />
          <Earnings data={data} />
          <div>
            <div className="text-xs text-gray-500 mb-1.5">Entry filters</div>
            <div className="flex flex-wrap gap-1.5">
              {Object.entries(data.modes).map(([k, v]) => (
                <span key={k} className={`text-[11px] px-2 py-0.5 rounded border ${
                  v === 'enforce' ? 'border-yellow-700 text-yellow-300' : v === 'log' ? 'border-gray-700 text-gray-300' : 'border-gray-800 text-gray-600'}`}>
                  {FILTER_NAMES[k] ?? k}: {MODE_LABEL[v] ?? v}
                </span>
              ))}
            </div>
            {b.news_vote != null && b.news_score != null && (
              <div className="mt-1.5 text-[11px] text-gray-500">
                News vote in the market bias: {b.news_vote > 0 ? '+1' : b.news_vote < 0 ? '−1' : '0'}
                {!b.news_vote_applied && b.bias_with_news && b.bias_with_news !== b.bias
                  ? ` (would make it ${b.bias_with_news}; not applied)` : b.news_vote_applied ? ' (applied)' : ' (not applied)'}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}
