import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Mail, Send } from 'lucide-react'
import api from '../../api/client'

interface AlertStatus {
  enabled: boolean
  configured: boolean
  to: string[]
  sent_today: number
  daily_cap: number
}

const getAlertStatus = () => api.get<AlertStatus>('/settings/alerts').then((r) => r.data)
const sendTestAlert = () => api.post<AlertStatus & { ok: boolean }>('/settings/alerts/test').then((r) => r.data)

export default function EmailAlertsPanel() {
  const qc = useQueryClient()
  const { data } = useQuery({ queryKey: ['alertStatus'], queryFn: getAlertStatus, refetchInterval: 60_000 })
  const test = useMutation({
    mutationFn: sendTestAlert,
    onSuccess: (d) => qc.setQueryData(['alertStatus'], d),
  })
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const err = (test.error as any)?.response?.data?.detail ?? (test.error ? String(test.error) : null)

  if (!data) return null
  const state = data.enabled ? { cls: 'text-green-400', text: 'On' }
    : data.configured ? { cls: 'text-yellow-400', text: 'Set up, but off (ALERT_EMAIL_ENABLED=false)' }
    : { cls: 'text-gray-400', text: 'Not set up' }

  return (
    <div>
      <div className="text-sm font-medium mb-2 flex items-center gap-2"><Mail size={14} /> Email alerts</div>
      <div className="text-xs space-y-1 text-gray-400">
        <div>Status: <span className={state.cls}>{state.text}</span></div>
        {data.to.length > 0 && <div>Sends to: {data.to.join(', ')}</div>}
        <div>Sent today: {data.sent_today} of {data.daily_cap}</div>
        <p className="text-gray-500 leading-relaxed pt-1">
          Trades opened and closed, the circuit breaker, red-flag news on a held stock, a market news shock and a
          day summary at 16:35 ET. The same alert isn't repeated within 30 minutes. Set it up in
          <code className="mx-1 text-gray-300">backend/.env</code>(SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD,
          ALERT_EMAIL_TO, ALERT_EMAIL_ENABLED; see .env.example) and restart the backend.
        </p>
      </div>
      <div className="mt-3 flex items-center gap-3">
        <button
          onClick={() => test.mutate()}
          disabled={!data.configured || test.isPending}
          className="text-xs px-3 py-1.5 rounded bg-gray-800 hover:bg-gray-700 disabled:opacity-40 flex items-center gap-1.5"
        >
          <Send size={12} /> {test.isPending ? 'Sending…' : 'Send test email'}
        </button>
        {test.isSuccess && <span className="text-xs text-green-400">Sent. Check your inbox.</span>}
        {err && <span className="text-xs text-red-400">{err}</span>}
      </div>
    </div>
  )
}
