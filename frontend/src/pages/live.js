import { usePoll, joinIncidents } from '../api'

/** Live, released incidents (workflow state + incident log joined) and hospitals. */
export function useLive(interval = 1200) {
  const state = usePoll('/api/incident-state', interval, {})
  const incidents = usePoll('/api/incidents', interval + 300, [])
  return {
    live: joinIncidents(state.data, incidents.data),
    offline: state.error,
    refresh: () => { state.refresh(); incidents.refresh() },
  }
}
