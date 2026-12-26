import type { Method } from '../../api/progress'
import { EvidenceBar, PctText, StatusBadge, fmtMoney, fmtPct } from './shared'

function Stat({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <div className="text-[11px] uppercase tracking-wide text-gray-500">{label}</div>
      <div className="text-sm font-medium text-gray-100 mt-0.5">{children}</div>
    </div>
  )
}

function Expectation({ m }: { m: Method }) {
  const e = m.expected
  if (!e) return null
  return (
    <div className="text-xs text-gray-400 border-t border-gray-800 pt-3">
      <span className="text-gray-500">Research said: </span>
      {e.cagr_pct !== null && <><span className="text-gray-200">{fmtPct(e.cagr_pct, 1)}/yr</span>, </>}
      {e.sharpe !== null && <>Sharpe <span className="text-gray-200">{e.sharpe.toFixed(2)}</span>, </>}
      {e.max_dd_pct !== null && <>worst drop <span className="text-gray-200">{fmtPct(e.max_dd_pct, 1)}</span> </>}
      {e.note && <span>{e.note} </span>}
      <span className="text-gray-600">({e.source})</span>
    </div>
  )
}

function BotCard({ m }: { m: Method }) {
  const j = m.journal
  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800 p-4 space-y-4">
      <Header m={m} />
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
        <Stat label="Equity">{fmtMoney(m.equity)}</Stat>
        <Stat label="Since start"><PctText v={m.total_pct} /></Stat>
        <Stat label="Today"><PctText v={m.today_pct} /></Stat>
        <Stat label="Worst drop"><PctText v={m.max_dd_pct} /></Stat>
      </div>
      {j?.all && (
        <div className="grid grid-cols-2 gap-3 text-xs">
          {([['All day trades', j.all], ['Last 30 days', j.last_30d]] as const).map(([label, s]) => s && (
            <div key={label} className="bg-gray-950/60 rounded-lg px-3 py-2 border border-gray-800">
              <div className="text-gray-500 mb-1">{label}</div>
              <div className="flex flex-wrap gap-x-3 gap-y-1 text-gray-300 tabular-nums">
                <span>{s.trades} trades</span>
                <span>{s.win_pct ?? '—'}% won</span>
                <span className={s.total_pnl >= 0 ? 'text-green-400' : 'text-red-400'}>{fmtMoney(s.total_pnl)}</span>
                {s.avg_pnl !== null && <span className="text-gray-500">{fmtMoney(s.avg_pnl)}/trade</span>}
              </div>
            </div>
          ))}
        </div>
      )}
      <Expectation m={m} />
    </div>
  )
}

const SLEEVE_LABEL: Record<string, string> = { noise: 'SPY/QQQ day trades', vol_spy: 'S&P 500 (vol-managed)', momentum: 'Long/short momentum' }
// slots 1-3 of the categorical order: identity of each sleeve, with its name always beside it
const SLEEVE_COLOR: Record<string, string> = { noise: '#338ced', vol_spy: '#e76624', momentum: '#00a888' }

function BlendCard({ m }: { m: Method }) {
  const s = m.sleeves
  const weights = s?.weights ?? null
  const dd = s?.drawdown
  const stop = s?.stop_drawdown
  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800 p-4 space-y-4">
      <Header m={m} />
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-4">
        <Stat label="Equity">{fmtMoney(m.equity)}</Stat>
        <Stat label="Since start"><PctText v={m.total_pct} /></Stat>
        <Stat label="Today"><PctText v={m.today_pct} /></Stat>
        <Stat label="Drop from high">
          {dd !== null && dd !== undefined ? fmtPct(-Math.abs(dd) * 100) : '—'}
          {stop ? <span className="text-gray-500 font-normal"> / stop at {fmtPct(-stop * 100, 1)}</span> : null}
        </Stat>
      </div>
      {weights && (
        <div>
          <div className="text-[11px] uppercase tracking-wide text-gray-500 mb-2">This month's split</div>
          <div className="flex h-2.5 rounded-full overflow-hidden gap-[2px] bg-gray-900">
            {Object.entries(weights).map(([k, w]) => (
              <div key={k} style={{ width: `${w * 100}%`, background: SLEEVE_COLOR[k] ?? '#9c9c9c' }} title={`${SLEEVE_LABEL[k] ?? k}: ${(w * 100).toFixed(0)}%`} />
            ))}
          </div>
          <div className="flex flex-wrap gap-x-4 gap-y-1 mt-2 text-xs text-gray-300">
            {Object.entries(weights).map(([k, w]) => (
              <span key={k} className="inline-flex items-center gap-1.5">
                <span className="w-2.5 h-2.5 rounded-sm" style={{ background: SLEEVE_COLOR[k] ?? '#9c9c9c' }} />
                {SLEEVE_LABEL[k] ?? k} <span className="tabular-nums text-gray-400">{(w * 100).toFixed(0)}%</span>
              </span>
            ))}
          </div>
          <div className="text-xs text-gray-500 mt-2 space-x-3">
            {s?.vol_weight !== null && s?.vol_weight !== undefined && <span>S&amp;P 500 sized at {s.vol_weight.toFixed(2)}× its share</span>}
            {s?.positions && (
              <span>Holding: {Object.keys(s.positions.noise ?? {}).length ? Object.entries(s.positions.noise).map(([k, q]) => `${k} ${q}`).join(', ') : 'no day trades'},{' '}
                {Object.values(s.positions.vol_spy ?? {})[0] ?? 0} VOO, {s.positions.momentum?.long ?? 0} long / {s.positions.momentum?.short ?? 0} short</span>
            )}
            {s?.momentum_planned?.fill_date && (s.positions?.momentum?.long ?? 0) === 0 && (
              <span>Momentum: {s.momentum_planned.long} long / {s.momentum_planned.short} short planned for {s.momentum_planned.fill_date}</span>
            )}
          </div>
        </div>
      )}
      <Expectation m={m} />
    </div>
  )
}

function Header({ m }: { m: Method }) {
  return (
    <div className="flex items-start justify-between gap-3">
      <div>
        <div className="flex items-center gap-2">
          <h3 className="font-semibold text-gray-100">{m.name}</h3>
          <StatusBadge status={m.status} />
        </div>
        <p className="text-xs text-gray-500 mt-1 max-w-prose">{m.status_note}</p>
      </div>
      <EvidenceBar days={m.days} />
    </div>
  )
}

export default function AccountCards({ methods }: { methods: Method[] }) {
  const bot = methods.find((m) => m.id === 'bot')
  const blend = methods.find((m) => m.id === 'blend')
  return (
    <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
      {bot && <BotCard m={bot} />}
      {blend && <BlendCard m={blend} />}
    </div>
  )
}
