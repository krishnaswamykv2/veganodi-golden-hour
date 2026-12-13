import { Fragment, useEffect, useRef, useState } from 'react'
import L from 'leaflet'
import 'leaflet/dist/leaflet.css'
import { Send, Bot, X, MessageCircle } from 'lucide-react'
import { postJSON, usePoll, fmtTime, roadRoute, WORKFLOW } from './api'

/* ------------------------------------------------------------------ primitives */
export function Card({ title, icon: Icon, right, children, className = '' }) {
  return (
    <section className={`card ${className}`}>
      {(title || right) && (
        <header className="card-head">
          <h3>{Icon && <Icon size={17} />} {title}</h3>
          {right}
        </header>
      )}
      <div className="card-body">{children}</div>
    </section>
  )
}

export function More({ title, children, open = false }) {
  return (
    <details className="more" open={open}>
      <summary>{title}</summary>
      <div className="card-body">{children}</div>
    </details>
  )
}

export function Sev({ level }) {
  const l = String(level || 'unknown').toLowerCase()
  return <span className={`sev sev-${l}`}>{l}</span>
}

export function Empty({ title, children }) {
  return <div className="empty">{title && <b>{title}</b>}{children}</div>
}

export function Stat({ label, value, tone }) {
  return <div className={`stat ${tone || ''}`}><div className="v">{value}</div><div className="l">{label}</div></div>
}

export function Tile({ k, v, tone }) {
  return <div className={`tile ${tone || ''}`}><div className="k">{k}</div><div className="v">{v}</div></div>
}

/* ------------------------------------------------------------------ triage + Golden Hour */
const TIER_TONE = { RED: 'crit', AMBER: 'warn', GREEN: '', UNKNOWN: '' }

/** Impact tier, impact speed and ALS/BLS. Dispatch-support estimate, not a diagnosis. */
export function TriageTiles({ triage }) {
  if (!triage) return null
  const speed = triage.closing_speed_kmh != null ? `${Math.round(triage.closing_speed_kmh)} ${triage.speed_label}` : 'unknown'
  return (
    <>
      <div className="tiles">
        <Tile k="Impact tier" v={`${triage.tier} · ${Math.round((triage.confidence || 0) * 100)}%`} tone={TIER_TONE[triage.tier]} />
        <Tile k="Impact speed" v={speed} />
        <Tile k="Send" v={`${triage.ambulance} ambulance`} tone={triage.ambulance === 'ALS' ? 'crit' : ''} />
      </div>
      <div className="tiny muted">{triage.ambulance_reason}. {triage.disclaimer}</div>
    </>
  )
}

export function fmtClock(s) {
  if (s == null) return '—'
  s = Math.max(0, Math.round(s))
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60
  return (h ? `${h}:` : '') + `${String(m).padStart(h ? 2 : 1, '0')}:${String(sec).padStart(2, '0')}`
}

/** Running clock since the crash plus stage times (T+). Built from recorded timestamps only. */
export function GoldenHour({ gh }) {
  const [now, setNow] = useState(() => Date.now() / 1000)
  useEffect(() => {
    if (!gh?.running) return undefined
    const id = setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => clearInterval(id)
  }, [gh?.running])
  if (!gh || gh.start == null) return null
  const elapsed = gh.running ? now - gh.start : gh.elapsed_s
  const tone = elapsed > 3600 ? 'crit' : elapsed > 2700 ? 'warn' : ''
  return (
    <div className="stack" style={{ gap: 6 }}>
      <div className="tiles">
        <Tile k={gh.running ? 'Golden Hour · since crash' : 'Golden Hour · crash to hospital'} v={fmtClock(elapsed)} tone={tone} />
        {gh.stages.filter((s) => s.key !== 'crash').map((s) => (
          <Tile key={s.key} k={s.label} v={s.t_plus_s == null ? '—' : `T+${fmtClock(s.t_plus_s)}`} />
        ))}
      </div>
    </div>
  )
}

export function Report({ title, text }) {
  if (!text) return null
  return <div className="report"><h4>{title}</h4><p>{text}</p></div>
}

export function ActivityList({ entries, max = 30 }) {
  if (!entries?.length) return <Empty>No activity yet.</Empty>
  return (
    <ul className="activity">
      {entries.slice(0, max).map((e, i) => (
        <li key={i}><span className="t">{fmtTime(e.timestamp)}</span><span>{e.message}</span></li>
      ))}
    </ul>
  )
}

const STEP_TEXT = {
  pending_ambulance_accept: 'Waiting for crew', ambulance_accepted: 'Crew accepted', en_route_to_scene: 'Driving to scene',
  arrived_at_scene: 'At scene', en_route_to_hospital: 'Driving to hospital', pending_hospital_accept: 'Waiting for hospital',
  hospital_accepted: 'Hospital ready', arrived_at_hospital: 'Handed over at hospital',
}
export const stepText = (s) => STEP_TEXT[s] || String(s || '').replace(/_/g, ' ')

/** Compact progress through the ambulance workflow. */
export function Steps({ status }) {
  const idx = WORKFLOW.indexOf(status)
  return (
    <div className="stack" style={{ gap: 6 }}>
      <div className="steps">{WORKFLOW.map((s, i) => <i key={s} className={i < idx ? 'done' : i === idx ? 'now' : ''} />)}</div>
      <div className="step-now"><b>{stepText(status)}</b><span>step {Math.max(1, idx + 1)} of {WORKFLOW.length}</span></div>
    </div>
  )
}

/* ------------------------------------------------------------------ map */
const COLORS = { incident: '#ef4444', ambulance: '#3b82f6', patrol: '#a855f7', ok: '#22c55e', bad: '#94a3b8', chosen: '#16a34a', sos: '#f59e0b' }

/** Leaflet map. Layers: incidents, ambulances, patrols, hospitals (coloured by suitability), routes. */
export function MapView({ incidents = [], ambulances = [], patrols = [], hospitals = [], routes = [], height = 320, onPick, pick, fitKey }) {
  const el = useRef(null)
  const map = useRef(null)
  const layer = useRef(null)
  const fitted = useRef(null)

  useEffect(() => {
    if (map.current || !el.current) return
    map.current = L.map(el.current, { zoomControl: true }).setView([12.967, 80.15], 13)
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { maxZoom: 19, attribution: '© OpenStreetMap' }).addTo(map.current)
    layer.current = L.layerGroup().addTo(map.current)
    setTimeout(() => { if (map.current) map.current.invalidateSize() }, 200)
    return () => { if (map.current) map.current.remove(); map.current = null }
  }, [])

  useEffect(() => {
    if (!map.current || !onPick) return
    const m = map.current
    const h = (e) => onPick({ lat: e.latlng.lat, lon: e.latlng.lng })
    m.on('click', h)
    return () => m.off('click', h)
  }, [onPick])

  useEffect(() => {
    if (!layer.current) return
    layer.current.clearLayers()
    const pts = []
    const dot = (lat, lon, color, r, tip, fill = 1, w = 3, stroke = '#fff') => {
      if (lat == null || lon == null) return
      L.circleMarker([lat, lon], { radius: r, color: stroke, weight: w, fillColor: color, fillOpacity: fill }).bindTooltip(tip).addTo(layer.current)
    }
    routes.forEach((r) => r.line?.length && L.polyline(r.line, { color: r.color || '#3b82f6', weight: r.weight || 4, opacity: .85, dashArray: r.dashed ? '7 7' : null }).addTo(layer.current))
    hospitals.forEach((h) => {
      const c = h.chosen ? COLORS.chosen : h.suitable === false ? COLORS.bad : COLORS.ok
      dot(h.lat, h.lon, c, h.chosen ? 10 : 7, `${h.chosen ? '✓ ' : ''}${h.name}${h.reason ? ' — ' + h.reason : ''}`, h.suitable === false ? .5 : 1, 2)
      if (h.chosen) pts.push([h.lat, h.lon])
    })
    incidents.forEach((i) => { dot(i.lat, i.lon, i.sos ? COLORS.sos : COLORS.incident, 11, i.label || 'Incident'); if (i.lat != null) pts.push([i.lat, i.lon]) })
    ambulances.forEach((a) => { dot(a.lat, a.lon, COLORS.ambulance, 8, a.label || 'Ambulance'); if (a.lat != null) pts.push([a.lat, a.lon]) })
    patrols.forEach((p) => { dot(p.lat, p.lon, COLORS.patrol, 8, p.label || 'Patrol'); if (p.lat != null) pts.push([p.lat, p.lon]) })
    if (pick) { dot(pick.lat, pick.lon, COLORS.sos, 12, 'SOS location'); pts.push([pick.lat, pick.lon]) }
    const key = fitKey ?? pts.length
    if (pts.length && fitted.current !== key) {
      map.current.fitBounds(L.latLngBounds(pts).pad(0.35), { maxZoom: 15 })
      fitted.current = key
    }
  }, [incidents, ambulances, patrols, hospitals, routes, pick, fitKey])

  return <div className="map" ref={el} style={{ height }} />
}

export function Legend({ items }) {
  return <div className="map-legend">{items.map(([c, t]) => <span key={t} style={{ '--c': COLORS[c] || c }}>{t}</span>)}</div>
}

/** Nearby hospitals for one incident: map + ranked list with why each was or wasn't chosen.
 *  Road route via OSRM when the internet allows it, straight line otherwise. */
export function HospitalMap({ incidentId, ambulance, height = 300, compact = false }) {
  const { data } = usePoll(incidentId ? `/api/incidents/${encodeURIComponent(incidentId)}/hospitals` : null, 5000)
  const [route, setRoute] = useState(null)
  const chosen = data?.hospitals?.find((h) => h.chosen)
  const assigned = data?.hospitals?.find((h) => h.name === data?.assigned) || chosen
  const inc = data?.incident

  useEffect(() => {
    let live = true
    if (inc && assigned) roadRoute(inc, assigned).then((r) => live && setRoute(r))
    return () => { live = false }
  }, [inc?.lat, inc?.lon, assigned?.name]) // eslint-disable-line react-hooks/exhaustive-deps

  if (!data) return <div className="nophoto">Loading nearby hospitals…</div>
  const line = route?.line || (inc && assigned ? [[inc.lat, inc.lon], [assigned.lat, assigned.lon]] : null)
  const list = data.hospitals.slice(0, compact ? 4 : 8)
  return (
    <div className="stack" style={{ gap: 10 }}>
      <MapView height={height} fitKey={incidentId}
        incidents={inc ? [{ ...inc, label: 'Incident' }] : []}
        ambulances={ambulance?.lat ? [ambulance] : []}
        hospitals={data.hospitals.map((h) => ({ ...h, chosen: h.name === assigned?.name }))}
        routes={line ? [{ line, color: '#16a34a', dashed: !route }] : []} />
      <div className="row between tiny muted">
        <Legend items={[['chosen', 'Going here'], ['ok', 'Can take patient'], ['bad', 'Skipped']]} />
        <span>{route ? `Road route ${route.km.toFixed(1)} km · ~${Math.round(route.min)} min` : 'Straight-line estimate (offline)'}</span>
      </div>
      <div className="list">
        {list.map((h) => (
          <div key={h.name} className={`item ${h.name === assigned?.name ? 'sel' : ''}`} style={{ cursor: 'default' }}>
            <div className="grow">
              <div className="t">{h.name === assigned?.name && '✓ '}{h.name}</div>
              <div className="s">
                {h.distance_km} km · {h.eta_min} min{h.trauma_center ? ' · Trauma' : ''}{h.icu ? ` · ICU ${h.capacity?.icu_beds_free ?? ''} free` : ''}
              </div>
            </div>
            {h.name === assigned?.name ? <span className="pill ok">Assigned</span>
              : h.suitable ? <span className="pill">Available</span>
              : <span className="pill crit">{h.reason}</span>}
          </div>
        ))}
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------ evidence + scene */
export function Evidence({ src }) {
  const [bad, setBad] = useState(!src)
  if (bad) return <div className="nophoto">No photo</div>
  return <img src={src} alt="Evidence" onError={() => setBad(true)} />
}

export function EvidenceGallery({ inc }) {
  const [open, setOpen] = useState(null)
  const items = (inc.evidence || []).map((e) => ({ src: `/api/evidence/${e.file}`, cap: `${e.device_id} · ${new Date(e.captured_at * 1000).toLocaleTimeString()}` }))
  if (!items.length && inc.photo_path) items.push({ src: `/api/evidence/${String(inc.photo_path).split(/[\\/]/).pop()}`, cap: 'Camera frame' })
  if (!items.length) return <div className="nophoto">No evidence photo yet. It appears as soon as the pole uploads it.</div>
  return (
    <>
      <div className="gallery">
        {items.map((it, i) => (
          <button key={it.src} className="shot" onClick={() => setOpen(i)} aria-label={`Open evidence ${i + 1}`}>
            <Evidence src={it.src} /><span>{it.cap}</span>
          </button>
        ))}
      </div>
      {open !== null && (
        <div className="lightbox" onClick={() => setOpen(null)} role="dialog">
          <img src={items[open].src} alt="Evidence enlarged" /><div>{items[open].cap} · tap to close</div>
        </div>
      )}
    </>
  )
}

const HAZ = { smoke: 'Smoke', fire: 'Fire', fluid_leak: 'Fluid leak', debris: 'Debris on road', lane_blocked: 'Lane blocked', overturned_vehicle: 'Vehicle overturned' }
const DIR = { N: 'north', NE: 'north-east', E: 'east', SE: 'south-east', S: 'south', SW: 'south-west', W: 'west', NW: 'north-west' }

export function hitAndRunText(h) {
  if (!h) return ''
  const desc = [h.colour, h.vehicle].filter(Boolean).join(' ') || 'vehicle'
  const when = h.at ? ' at ' + new Date(h.at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : ''
  return `Possible hit-and-run: ${desc} left the scene${h.direction ? ' heading ' + (DIR[h.direction] || h.direction) : ''}${when}`
}

export function HitAndRunBanner({ scene }) {
  if (!scene?.hit_and_run) return null
  return <div className="hr-banner" role="alert">⚠ {hitAndRunText(scene.hit_and_run)}</div>
}

export const hazardList = (scene) => (scene?.hazards || []).map((h) => HAZ[h] || h)

/** AI-observed scene facts. role = police | ambulance | hospital (each sees what it needs). */
export function ScenePanel({ scene, role = 'police', incidentId }) {
  if (!scene) return null
  const p = scene.people || {}
  const vehicles = (scene.vehicles || []).map((v) => [v.colour, v.type].filter(Boolean).join(' ') +
    (v.overturned ? ' (overturned)' : v.damage && !['unknown', 'none visible'].includes(v.damage) ? ` (${v.damage} damage)` : ''))
  const hz = hazardList(scene)
  const rows = []
  if (role === 'police') rows.push(['Vehicles', vehicles.join(', ') || 'none detected'])
  rows.push(['People', p.count == null ? 'unknown' : `${p.count} in view${p.down ? ` · ${p.down} on the road` : ''}`])
  if (scene.helmet_missing) rows.push(['Safety', 'Rider without helmet — head injury likely'])
  if (role === 'police') rows.push(['Belongings', (scene.belongings || []).map((b) => `${b.count} ${b.item}`).join(', ') || 'none detected'])
  rows.push(['Hazards', hz.length ? hz.join(', ') : scene.hazards_assessed ? 'none visible' : 'not assessed'])
  return (
    <div className="scene">
      <div className="scene-h">AI-observed scene · verify on arrival</div>
      <dl className="kv">{rows.map(([k, v]) => <Fragment key={k}><dt>{k}</dt><dd>{v}</dd></Fragment>)}</dl>
      {role === 'police' && incidentId && <PlateReadout incidentId={incidentId} />}
    </div>
  )
}

function PlateReadout({ incidentId }) {
  const [data, setData] = useState(null)
  useEffect(() => {
    let live = true
    let key = ''
    try { key = localStorage.getItem('vn_police_key') || '' } catch { /* no storage */ }
    if (!key) return
    fetch(`/api/police/incidents/${encodeURIComponent(incidentId)}/plates`, { headers: { 'X-Police-Key': key } })
      .then((r) => (r.ok ? r.json() : null)).then((d) => live && setData(d)).catch(() => {})
    return () => { live = false }
  }, [incidentId])
  if (!data) return null
  return (
    <div className="row small"><span className="muted">🔒 Number plate</span>
      {data.plates?.length ? data.plates.map((pl) => <span key={pl.text} className="plate">{pl.text}{pl.confidence ? ` · ${Math.round(pl.confidence * 100)}%` : ''}</span>)
        : <span className="muted">{data.status}</span>}
    </div>
  )
}

/* ------------------------------------------------------------------ assistant drawer */
export function Assistant({ role, title = 'Assistant', placeholder = 'Ask about the current incident…' }) {
  const [open, setOpen] = useState(false)
  const [msgs, setMsgs] = useState([])
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const end = useRef(null)
  useEffect(() => { end.current?.scrollIntoView({ block: 'nearest' }) }, [msgs, open])

  async function send(e) {
    e.preventDefault()
    const m = text.trim()
    if (!m || busy) return
    const history = msgs.slice(-4)
    setMsgs((x) => [...x, { role: 'user', content: m }]); setText(''); setBusy(true)
    try {
      const r = await postJSON('/api/chat', { role, message: m, history })
      setMsgs((x) => [...x, { role: 'assistant', content: r.reply }])
    } catch (err) {
      setMsgs((x) => [...x, { role: 'assistant', content: `Assistant unavailable (${err.message}).` }])
    } finally { setBusy(false) }
  }

  return (
    <>
      <button className="btn primary assist-fab" onClick={() => setOpen((o) => !o)} aria-label="Assistant">
        {open ? <X size={18} /> : <MessageCircle size={18} />} {open ? 'Close' : 'Ask'}
      </button>
      {open && (
        <section className="card assist">
          <header className="card-head"><h3><Bot size={17} /> {title}</h3></header>
          <p className="tiny muted" style={{ margin: '6px 16px' }}>Answers use only live system data.</p>
          <div className="chat-log">
            {msgs.map((m, i) => <div key={i} className={`bubble ${m.role}`}>{m.content}</div>)}
            {busy && <div className="bubble assistant muted">…</div>}
            <div ref={end} />
          </div>
          <form className="chat-in" onSubmit={send}>
            <input className="field" value={text} onChange={(e) => setText(e.target.value)} placeholder={placeholder} />
            <button className="btn primary" disabled={busy || !text.trim()} aria-label="Send"><Send size={16} /></button>
          </form>
        </section>
      )}
    </>
  )
}
