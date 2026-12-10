import axios from 'axios'

const api = axios.create({ baseURL: '/api/v1' })

export interface Headline {
  title: string
  source: string
  url: string | null
  published_at: number
  score: number
  tags: string[]
  macro?: string[]
  red_flags?: string[]
}

export interface EconEvent {
  at: string
  date: string
  time: string
  type: 'fomc' | 'cpi' | 'jobs' | 'gdp' | 'pce'
  name: string
  window_start: string
  window_end: string
  active: boolean
  minutes_until: number
}

export interface EarningsRow {
  ticker: string
  held: boolean
  at: string
  session: string
  estimate: boolean
  today: boolean
}

export type FilterMode = 'off' | 'log' | 'enforce'

export interface MarketNews {
  mood: {
    score: number | null
    recent_mood: number | null
    shock: boolean | null
    shock_reason: string | null
    headline_count: number | null
    macro_count: number | null
    updated_at: number | null
    stale: boolean
  }
  headlines: Headline[]
  latest: Headline[]
  events: { today: EconEvent[]; upcoming: EconEvent[]; warning: string | null }
  earnings: EarningsRow[]
  bias_news: {
    bias: string
    news_score: number | null
    news_vote: number | null
    news_vote_applied: boolean | null
    bias_with_news?: string | null
  }
  modes: Record<string, FilterMode>
}

export interface TickerNews {
  ticker: string
  headlines: (Headline & { symbols: string[] })[]
  earnings: { at: string; session: string; estimate: boolean }[]
  earnings_reason: string | null
  red_flag_reason: string | null
}

export const getMarketNews = (refresh = false) =>
  api.get<MarketNews>('/news/market', { params: refresh ? { refresh: true } : {} }).then(r => r.data)
export const getTickerNews = (ticker: string) =>
  api.get<TickerNews>(`/news/${encodeURIComponent(ticker)}`).then(r => r.data)
