import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { ArrowRight } from 'lucide-react'
import { getProgress } from '../../api/progress'
import { PctText, StatusBadge } from './shared'

/** One-line view of every method for the Dashboard; the full picture is on /strategies. */
export default function StrategySummaryStrip() {
  const { data } = useQuery({ queryKey: ['progress'], queryFn: () => getProgress(), refetchInterval: 60_000 })
  if (!data) return null
  const bot = data.methods.find((m) => m.id === 'bot')
  const blend = data.methods.find((m) => m.id === 'blend')
  const shadow = data.methods.filter((m) => m.kind === 'shadow')
  const scored = shadow.filter((m) => m.days > 0 && m.total_pct !== null)
  const best = [...scored].sort((a, b) => (b.total_pct ?? 0) - (a.total_pct ?? 0))[0]
  return (
    <div className="bg-gray-900 rounded-xl border border-gray-800 px-4 py-3 flex flex-wrap items-center gap-x-6 gap-y-2 text-sm">
      {bot && (
        <div className="flex items-center gap-2">
          <span className="text-gray-400">Bot</span><StatusBadge status={bot.status} />
          <PctText v={bot.total_pct} /><span className="text-xs text-gray-500">since start</span>
        </div>
      )}
      {blend && (
        <div className="flex items-center gap-2">
          <span className="text-gray-400">Blend</span><StatusBadge status={blend.status} />
          {blend.days > 0 ? <PctText v={blend.total_pct} /> : <span className="text-xs text-gray-500">{blend.status_note}</span>}
        </div>
      )}
      <div className="flex items-center gap-2">
        <span className="text-gray-400">Shadow</span>
        <span className="text-gray-200">{shadow.length} strategies</span>
        {best && <span className="text-xs text-gray-500">leader so far: {best.name} <PctText v={best.total_pct} /></span>}
      </div>
      <Link to="/strategies" className="ml-auto inline-flex items-center gap-1 text-xs text-blue-400 hover:text-blue-300">
        All strategies <ArrowRight size={12} />
      </Link>
    </div>
  )
}
