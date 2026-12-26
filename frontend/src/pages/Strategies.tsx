import { useQuery, useQueryClient } from '@tanstack/react-query'
import { RefreshCw, Info } from 'lucide-react'
import dayjs from 'dayjs'
import { getProgress } from '../api/progress'
import AccountCards from '../components/progress/AccountCards'
import ComparisonChart from '../components/progress/ComparisonChart'
import Leaderboard from '../components/progress/Leaderboard'
import { AddonsPanel, ResearchPanel } from '../components/progress/ResearchPanels'

export default function Strategies() {
  const qc = useQueryClient()
  const { data, isLoading, isFetching, error } = useQuery({
    queryKey: ['progress'], queryFn: () => getProgress(), refetchInterval: 60_000,
  })
  const refresh = async () => {
    const fresh = await getProgress(true)
    qc.setQueryData(['progress'], fresh)
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">Strategies</h1>
          <p className="text-sm text-gray-500 mt-1">Every trading method, how it is doing, and what its research said to expect.</p>
        </div>
        <div className="flex items-center gap-3 text-xs text-gray-500">
          {data && <span>Updated {dayjs(data.updated_at).format('MMM D, HH:mm')}</span>}
          <button onClick={refresh} disabled={isFetching}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-gray-700 text-gray-300 hover:bg-gray-800 disabled:opacity-50">
            <RefreshCw size={13} className={isFetching ? 'animate-spin' : ''} /> Refresh
          </button>
        </div>
      </div>

      <div className="flex gap-3 bg-blue-950/30 border border-blue-900/50 rounded-xl px-4 py-3 text-xs text-gray-400 leading-relaxed">
        <Info size={14} className="text-blue-400 flex-shrink-0 mt-0.5" />
        <div>
          <strong className="text-gray-300">Paper accounts</strong> place real paper orders on Alpaca.{' '}
          <strong className="text-gray-300">Shadow</strong> strategies are recorded each weekday at 5 pm ET with no orders sent, so their record can't be tuned afterwards.
          Judge a method against <strong className="text-gray-300">SPY over the same days</strong> and against what its research expected, and only after about six months:
          the bar under <em>Record</em> fills as that history builds up.
        </div>
      </div>

      {error && (
        <div className="bg-red-900/30 border border-red-700 rounded-lg px-4 py-3 text-sm text-red-300">
          Couldn't load strategy progress: {(error as Error).message}
        </div>
      )}
      {isLoading && <div className="text-sm text-gray-500">Loading every method's record…</div>}

      {data && (
        <>
          <AccountCards methods={data.methods} />
          <ComparisonChart data={data} fetching={isFetching} />
          <Leaderboard data={data} />
          <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
            <AddonsPanel data={data} />
            <ResearchPanel data={data} />
          </div>
        </>
      )}
    </div>
  )
}
