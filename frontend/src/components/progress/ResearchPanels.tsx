import { useState } from 'react'
import { CheckCircle2, ChevronDown, ChevronRight, CircleSlash, FileText, XCircle } from 'lucide-react'
import type { Progress } from '../../api/progress'
import { fmtPct } from './shared'

export function AddonsPanel({ data }: { data: Progress }) {
  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800">
      <div className="px-4 py-3 border-b border-gray-800">
        <h2 className="text-sm font-semibold text-gray-100">Bot add-ons and entry filters</h2>
        <p className="text-xs text-gray-500">Pieces that change how the day-trading bot scores or filters trades. Off until they prove themselves.</p>
      </div>
      <ul className="divide-y divide-gray-800">
        {data.addons.map((a) => {
          const logging = a.value === 'log'
          return (
            <li key={a.name} className="px-4 py-2.5 flex items-center justify-between gap-3 text-sm">
              <div>
                <div className="text-gray-200">{a.name}</div>
                <div className="text-xs text-gray-500">{a.detail}</div>
              </div>
              <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-xs whitespace-nowrap ${
                a.on ? 'bg-green-950/60 text-green-300 border-green-900'
                  : logging ? 'bg-blue-950/50 text-blue-300 border-blue-900'
                  : 'bg-gray-800 text-gray-400 border-gray-700'}`}>
                {a.on ? <CheckCircle2 size={12} aria-hidden /> : logging ? <FileText size={12} aria-hidden /> : <CircleSlash size={12} aria-hidden />}
                {logging ? 'Logging only'
                  : a.value === 'on' || a.value === 'off' ? (a.on ? 'On' : 'Off')
                  : `${a.on ? 'On' : 'Off'} · ${a.value}`}
              </span>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

export function ResearchPanel({ data }: { data: Progress }) {
  const [showWf, setShowWf] = useState(false)
  const r = data.research
  const passed = r.walk_forward.filter((w) => w.passed).length
  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800">
      <div className="px-4 py-3 border-b border-gray-800">
        <h2 className="text-sm font-semibold text-gray-100">Research record</h2>
        <p className="text-xs text-gray-500">What was tested before anything went live, and why some ideas were dropped.</p>
      </div>

      <button onClick={() => setShowWf((v) => !v)} aria-expanded={showWf}
        className="w-full px-4 py-3 flex items-center gap-2 text-left text-sm hover:bg-gray-800/40 border-b border-gray-800">
        {showWf ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        <span className="text-gray-200">Walk-forward lab, 2011-2026</span>
        <span className="text-xs text-gray-500">
          {passed} of {r.walk_forward.length} passed · SPY held: {fmtPct(r.walk_forward_spy.cagr_pct, 1)}/yr, Sharpe {r.walk_forward_spy.sharpe}
        </span>
      </button>
      {showWf && (
        <div className="overflow-x-auto border-b border-gray-800">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-gray-500 text-left border-b border-gray-800">
                <th className="px-4 py-2 font-medium">Strategy</th>
                <th className="px-3 py-2 font-medium">Result</th>
                <th className="px-3 py-2 font-medium text-right">Return/yr</th>
                <th className="px-3 py-2 font-medium text-right">Sharpe</th>
                <th className="px-3 py-2 font-medium text-right">Worst drop</th>
                <th className="px-3 py-2 font-medium">Now</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-800/70">
              {r.walk_forward.map((w) => (
                <tr key={w.id}>
                  <td className="px-4 py-1.5 text-gray-200">{w.name}</td>
                  <td className="px-3 py-1.5">
                    <span className={`inline-flex items-center gap-1 ${w.passed ? 'text-green-300' : 'text-red-300'}`}>
                      {w.passed ? <CheckCircle2 size={12} aria-hidden /> : <XCircle size={12} aria-hidden />}{w.passed ? 'Passed' : 'Failed'}
                    </span>
                  </td>
                  <td className="px-3 py-1.5 text-right tabular-nums text-gray-300">{fmtPct(w.cagr_pct, 1)}</td>
                  <td className="px-3 py-1.5 text-right tabular-nums text-gray-300">{w.sharpe.toFixed(2)}</td>
                  <td className="px-3 py-1.5 text-right tabular-nums text-gray-300">{fmtPct(w.max_dd_pct, 1)}</td>
                  <td className="px-3 py-1.5 text-gray-500">{w.shadowed ? 'in the shadow test' : 'dropped'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <div className="px-4 pt-3 pb-1 text-xs text-gray-500">Tested and dropped</div>
      <ul className="px-4 pb-4 space-y-2">
        {r.rejected.map((x) => (
          <li key={x.name} className="text-xs">
            <div className="flex items-center gap-1.5 text-gray-200">
              <XCircle size={12} className="text-red-400 shrink-0" aria-hidden />{x.name}
              <span className="text-gray-600">· {x.tested}</span>
            </div>
            <div className="text-gray-500 ml-[18px]">{x.verdict}</div>
          </li>
        ))}
      </ul>
    </div>
  )
}
