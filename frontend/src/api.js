import { useCallback, useEffect, useRef, useState } from 'react'

// All calls are relative; Vite proxies /api to the FastAPI server on :8000.
export const API = ''

export async function getJSON(path, headers = {}) {
  const r = await fetch(API + path, { cache: 'no-store', headers })
  if (!r.ok) {
    const err = new Error(`${r.status} ${path}`)
    err.status = r.status
    throw err
  }
  return r.json()
}

export async function postJSON(path, body = {}, headers = {}) {
  const r = await fetch(API + path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...headers },
    body: JSON.stringify(body),
  })
  let data = null
  try { data = await r.json() } catch { data = null }
  if (!r.ok) {
    const err = new Error((data && data.detail) || `${r.status} ${path}`)
    err.status = r.status
    throw err
  }
  return data
}

/** Polls an endpoint; returns { data, error, refresh }. path=null pauses polling. */
export function usePoll(path, intervalMs = 1500, initial = null, headers = null) {
  const [data, setData] = useState(initial)
  const [error, setError] = useState(null)
  const alive = useRef(true)
  const hdr = JSON.stringify(headers || {})

  const refresh = useCallback(async () => {
    if (!path) return
    try {
      const d = await getJSON(path, JSON.parse(hdr))
      if (alive.current) { setData(d); setError(null) }
    } catch (e) {
      if (alive.current) setError(e.message)
    }
  }, [path, hdr])

  useEffect(() => {
    alive.current = true
    refresh()
    const t = setInterval(refresh, intervalMs)
    return () => { alive.current = false; clearInterval(t) }
  }, [refresh, intervalMs])

  return { data, error, refresh }
}

export const basename = (p) => (p ? String(p).split(/[\\/]/).pop() : '')

export function fmtTime(ts) {
  if (!ts) return '—'
  const d = typeof ts === 'number' ? new Date(ts * 1000) : new Date(ts.replace(' ', 'T'))
  return isNaN(d) ? String(ts) : d.toLocaleTimeString()
}

export function storageGet(key, fallback) {
  try { return localStorage.getItem(key) ?? fallback } catch { return fallback }
}
export function storageSet(key, value) {
  try { localStorage.setItem(key, value) } catch { /* storage unavailable */ }
}

// Which portal is allowed to *request* each workflow step.
export const STEP_OWNER = {
  ambulance_accepted: 'ambulance',
  en_route_to_scene: 'ambulance',
  arrived_at_scene: 'ambulance',
  en_route_to_hospital: 'ambulance',
  pending_hospital_accept: 'ambulance',
  hospital_accepted: 'hospital',
  arrived_at_hospital: 'ambulance',
}

export const STEP_ACTION = {
  ambulance_accepted: 'Accept job',
  en_route_to_scene: 'Depart to scene',
  arrived_at_scene: 'Arrived at scene',
  en_route_to_hospital: 'Patient loaded — go to hospital',
  pending_hospital_accept: 'Request hospital handover',
  hospital_accepted: 'Accept incoming patient',
  arrived_at_hospital: 'Arrived at hospital',
}

export const WORKFLOW = [
  'pending_ambulance_accept',
  'ambulance_accepted',
  'en_route_to_scene',
  'arrived_at_scene',
  'en_route_to_hospital',
  'pending_hospital_accept',
  'hospital_accepted',
  'arrived_at_hospital',
]

export function nextStep(status) {
  const i = WORKFLOW.indexOf(status)
  return i >= 0 && i < WORKFLOW.length - 1 ? WORKFLOW[i + 1] : null
}

/** Merge incident-state (workflow) records with incident log entries (reports, photos). */
export function joinIncidents(stateMap, incidents) {
  const byId = Object.fromEntries((incidents || []).map((i) => [i.incident_id, i]))
  return Object.values(stateMap || {})
    .map((s) => {
      const log = byId[s.incident_id] || {}
      // workflow state wins for live fields; the incident log holds evidence added later
      return { ...log, ...s, photo_path: s.photo_path || log.photo_path, evidence: log.evidence || [],
               damage_assessment: log.damage_assessment || s.damage_assessment }
    })
    .sort((a, b) => String(b.incident_id).localeCompare(String(a.incident_id)))
}


/* ---------- police session (key + officer, kept in this browser) ---------- */
export function policeSession() {
  return { key: storageGet('vn_police_key', ''), officer: storageGet('vn_officer', '') }
}
export function policeHeaders() {
  const s = policeSession()
  return { 'X-Police-Key': s.key, 'X-Officer': s.officer || 'Officer' }
}

/* ---------- small helpers ---------- */
export const SEV_ORDER = { critical: 3, severe: 2, moderate: 1, minor: 0 }
export const isOpenJob = (i) => i.workflow_status !== 'arrived_at_hospital' && !i.closed
export const deskName = (i) => (i.desk_ref != null ? `Desk #${i.desk_ref}` : `#${String(i.incident_id).slice(-6)}`)
export function minutesAgo(ts) {
  if (!ts) return ''
  const t = typeof ts === 'number' ? ts * 1000 : Date.parse(String(ts).replace(' ', 'T'))
  const m = Math.max(0, Math.round((Date.now() - t) / 60000))
  return m < 1 ? 'just now' : m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`
}

/** Road route from the free OSRM demo server (needs internet). Falls back to null. */
const routeCache = new Map()
export async function roadRoute(from, to) {
  if (!from?.lat || !to?.lat) return null
  const k = [from.lat, from.lon, to.lat, to.lon].map((x) => x.toFixed(4)).join(',')
  if (routeCache.has(k)) return routeCache.get(k)
  try {
    const ctl = new AbortController()
    const t = setTimeout(() => ctl.abort(), 4000)
    const r = await fetch(`https://router.project-osrm.org/route/v1/driving/${from.lon},${from.lat};${to.lon},${to.lat}?overview=full&geometries=geojson`, { signal: ctl.signal })
    clearTimeout(t)
    const d = await r.json()
    const rt = d.routes?.[0]
    const out = rt ? { line: rt.geometry.coordinates.map(([lon, lat]) => [lat, lon]), km: rt.distance / 1000, min: rt.duration / 60 } : null
    routeCache.set(k, out)
    return out
  } catch {
    routeCache.set(k, null)
    return null
  }
}
