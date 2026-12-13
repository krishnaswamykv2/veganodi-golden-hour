import { useState } from 'react'
import { Siren, Truck, Hospital as HospitalIcon, Users, Phone, MapPin, FileText, Camera, Megaphone } from 'lucide-react'
import {
  usePoll, postJSON, joinIncidents, nextStep, STEP_OWNER, STEP_ACTION,
} from '../api'
import {
  Card, Sev, Empty, MapView, ChatBox, Report, WorkflowTrack, AwaitingControl, EvidenceGallery, ScenePanel, HitAndRunBanner,
} from '../components'

/** Live, released incidents with workflow + reports joined. */
function useLive() {
  const state = usePoll('/api/incident-state', 1200, {})
  const incidents = usePoll('/api/incidents', 1500, [])
  const hospitals = usePoll('/api/hospitals', 60000, [])
  const refresh = () => { state.refresh(); incidents.refresh() }
  return {
    live: joinIncidents(state.data, incidents.data),
    hospitals: hospitals.data || [],
    offline: state.error,
    refresh,
  }
}

/** Moves the incident to the next workflow step if this portal owns that step.
 *  No approval needed after dispatch; the Control Station sees every update live. */
function StepButton({ inc, role, onDone }) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const step = nextStep(inc.workflow_status)
  if (inc.closed || !step || STEP_OWNER[step] !== role) return null

  async function ask() {
    setBusy(true); setErr('')
    try {
      await postJSON('/api/advance-status', { incident_id: inc.incident_id, new_status: step, requested_by: role })
    } catch (e) {
      if (e.status !== 409) setErr(e.message)
    } finally { setBusy(false); onDone() }
  }

  return (
    <div className="stepbtn">
      <button className="btn primary" disabled={busy} onClick={ask}>
        {STEP_ACTION[step]}
      </button>
      {err && <span className="err small">{err}</span>}
    </div>
  )
}

function IncidentMap({ inc, hospitals, showAmbulance = true, height = 260 }) {
  return (
    <MapView
      height={height}
      incidents={[{ lat: inc.location?.lat, lon: inc.location?.lon, label: `Incident #${inc.incident_id}` }]}
      ambulances={showAmbulance ? [{ ...inc.current_ambulance_pos, label: inc.ambulance?.vehicle_no }] : []}
      hospitals={hospitals.map((h) => ({ ...h, highlight: h.name === inc.recommended_hospital?.name }))}
      routes={showAmbulance && inc.recommended_hospital?.lat ? [[
        [inc.location.lat, inc.location.lon],
        [inc.recommended_hospital.lat, inc.recommended_hospital.lon],
      ]] : []}
    />
  )
}

function Header({ inc }) {
  return (
    <div className="row between">
      <b>
        {inc.desk_ref != null ? <span className="desk-id">Desk #{inc.desk_ref}</span> : null}
        <span className="muted small"> {inc.incident_id}</span>
      </b>
      <span className="row">
        {inc.closed && <span className="pill-closed">{inc.closed_reason === 'resolved' ? 'Closed by Control Station' : 'Stood down'}</span>}
        <Sev level={inc.severity} />
      </span>
    </div>
  )
}

const isOpen = (i) => i.workflow_status !== 'arrived_at_hospital' && !i.closed

function Offline({ offline, children }) {
  return <Empty>{offline ? 'Backend offline — start server.py on port 8000.' : children}</Empty>
}

/* ---------------- Police ---------------- */
export function Police() {
  const { live, hospitals, offline } = useLive()
  return (
    <div className="grid portal">
      <div className="span-2 stack">
        {live.length === 0 && <Card title="Police command" icon={Siren}><Offline offline={offline}>No incidents released to Police.</Offline></Card>}
        {live.map((inc) => (
          <Card key={inc.incident_id} title="Police case file" icon={Siren}>
            <Header inc={inc} />
            <HitAndRunBanner scene={inc.scene} />
            <p className="muted small">
              {inc.source === 'control_station'
                ? <>Roadside poles {(inc.device_ids || []).join(', ')} · {inc.city}/{inc.zone}</>
                : (inc.object_classes || []).join(' ↔ ')}
              {' '}· {inc.timestamp} · {inc.location?.lat}, {inc.location?.lon}
            </p>
            {inc.damage_assessment?.damage_level && inc.damage_assessment.damage_level !== 'unknown' && (
              <p className="small">Visible damage: <b>{inc.damage_assessment.damage_level}</b>
                {inc.damage_assessment.indicators_observed?.length ? ` — ${inc.damage_assessment.indicators_observed.join(', ')}` : ''}</p>
            )}
            {inc.operator_notes && <p className="small">Control Station note: {inc.operator_notes}</p>}
            <div className="two">
              <div>
                <div className="sub"><Camera size={13} /> Evidence ({(inc.evidence || []).length || (inc.photo_path ? 1 : 0)})</div>
                <EvidenceGallery inc={inc} />
              </div>
              <IncidentMap inc={inc} hospitals={hospitals} height={220} />
            </div>
            <ScenePanel scene={inc.scene} role="police" incidentId={inc.incident_id} />
            <Report title="Police report" text={inc.reports?.police_report} source={inc.reports_source} />
            {inc.tracking_notes && Object.values(inc.tracking_notes).some(Boolean) && (
              <p className="small muted">Tracking notes: {Object.entries(inc.tracking_notes).filter(([, v]) => v).map(([k]) => k.replace(/_/g, ' ')).join(', ')}</p>
            )}
            <WorkflowTrack status={inc.workflow_status} pending={inc.pending_control_approval} />
          </Card>
        ))}
      </div>
      <ChatBox role="police" title="Police tactical assistant" />
    </div>
  )
}

/* ---------------- Ambulance ---------------- */
export function Ambulance() {
  const { live, hospitals, offline, refresh } = useLive()
  const active = live.filter(isOpen)
  const done = live.filter((i) => !isOpen(i))
  return (
    <div className="grid portal">
      <div className="span-2 stack">
        {active.length === 0 && <Card title="Ambulance dispatch" icon={Truck}><Offline offline={offline}>No active jobs. Standing by.</Offline></Card>}
        {active.map((inc) => (
          <Card key={inc.incident_id} title={`Job · ${inc.ambulance?.id || ''}`} icon={Truck}>
            <Header inc={inc} />
            <div className="driver">
              <div><b>{inc.ambulance?.name}</b><div className="muted small">{inc.ambulance?.vehicle_no}</div></div>
              <a className="btn ghost sm" href={`tel:${inc.ambulance?.phone}`}><Phone size={13} /> {inc.ambulance?.phone}</a>
              <a className="btn ghost sm" target="_blank" rel="noreferrer"
                href={`https://www.google.com/maps/dir/?api=1&destination=${inc.location?.lat},${inc.location?.lon}`}>
                <MapPin size={13} /> Navigate
              </a>
            </div>
            <ScenePanel scene={inc.scene} role="ambulance" incidentId={inc.incident_id} />
            <p className="small"><b>Take patient to:</b> {inc.recommended_hospital?.name} · {inc.recommended_hospital?.distance_km} km · ETA {inc.recommended_hospital?.eta_min} min</p>
            <IncidentMap inc={inc} hospitals={hospitals} />
            <Report title="Dispatcher report" text={inc.reports?.dispatcher_report} source={inc.reports_source} />
            <WorkflowTrack status={inc.workflow_status} pending={inc.pending_control_approval} />
            <AwaitingControl pending={inc.pending_control_approval} />
            <StepButton inc={inc} role="ambulance" onDone={refresh} />
            {nextStep(inc.workflow_status) === 'hospital_accepted' && !inc.awaiting_control_station && (
              <p className="small muted">Waiting for the hospital to accept the patient.</p>
            )}
          </Card>
        ))}
        {done.length > 0 && (
          <Card title="Completed jobs" icon={FileText}>
            <ul className="decisions">{done.map((i) => <li key={i.incident_id}>{i.desk_ref != null ? `Desk #${i.desk_ref}` : `#${i.incident_id}`} → {i.recommended_hospital?.name}{i.closed ? ' (closed by Control Station)' : ''}</li>)}</ul>
          </Card>
        )}
      </div>
      <ChatBox role="ambulance" title="EMS dispatch assistant" />
    </div>
  )
}

/* ---------------- Hospital ---------------- */
export function Hospital() {
  const { live: all, offline, refresh } = useLive()
  const live = all.filter((i) => !i.closed)
  return (
    <div className="grid portal">
      <div className="span-2 stack">
        {live.length === 0 && <Card title="Hospital triage" icon={HospitalIcon}><Offline offline={offline}>No incoming patients.</Offline></Card>}
        {live.map((inc) => {
          const rec = inc.recommended_hospital || {}
          const near = inc.nearest_hospital_by_distance_only || {}
          const dmg = inc.damage_assessment || {}
          return (
            <Card key={inc.incident_id} title={`Incoming → ${rec.name || ''}`} icon={HospitalIcon}>
              <Header inc={inc} />
              <div className="stats">
                <div className="stat"><div className="stat-v">{rec.eta_min ?? '—'}</div><div className="stat-l">ETA (min)</div></div>
                <div className="stat"><div className="stat-v">{rec.trauma_center ? 'Yes' : 'No'}</div><div className="stat-l">Trauma needed</div></div>
                <div className="stat"><div className="stat-v">{rec.icu ? 'Yes' : 'No'}</div><div className="stat-l">ICU</div></div>
              </div>
              {near.name && near.name !== rec.name && (
                <p className="small"><b>Why this hospital:</b> {near.name} is closer but lacks the required capability for a {inc.severity} case.</p>
              )}
              {dmg.damage_level && dmg.damage_level !== 'unknown' && (
                <p className="small muted">Visible vehicle damage: {dmg.damage_level} (vision estimate, not a medical diagnosis)</p>
              )}
              <ScenePanel scene={inc.scene} role="hospital" incidentId={inc.incident_id} />
              <Report title="Dispatcher report" text={inc.reports?.dispatcher_report} source={inc.reports_source} />
              <WorkflowTrack status={inc.workflow_status} pending={inc.pending_control_approval} />
              <AwaitingControl pending={inc.pending_control_approval} />
              <StepButton inc={inc} role="hospital" onDone={refresh} />
            </Card>
          )
        })}
      </div>
      <ChatBox role="hospital" title="Clinical triage assistant" />
    </div>
  )
}

/* ---------------- Citizen ---------------- */
export function Citizen() {
  const { live, offline } = useLive()
  const active = live.filter(isOpen)
  // the one public incident map is owned by the Control Station desk
  const pub = usePoll('/api/public-incidents', 5000, { ok: false, incidents: [] })
  const publicIncs = (pub.data?.incidents || []).filter((i) => i.status === 'confirmed')
  const deskMap = `${window.location.protocol}//${window.location.hostname}:8100/map`
  return (
    <div className="grid portal">
      <div className="span-2 stack">
        <Card title="Public safety alerts" icon={Megaphone}>
          {active.length === 0 ? <Offline offline={offline}>No active alerts near you. Roads are under normal monitoring.</Offline> :
            active.map((inc) => (
              <div key={inc.incident_id} className="alert">
                <div className="row between"><b><Users size={14} /> Emergency response in progress</b><span className="muted small">{inc.timestamp}</span></div>
                <p>{inc.reports?.citizen_alert || 'An incident has been detected nearby. Emergency services are responding. Please keep the road clear.'}</p>
              </div>
            ))}
        </Card>
        <Card title="Area to avoid" icon={MapPin}
          right={<a className="btn ghost sm" href={deskMap} target="_blank" rel="noreferrer">Open public map</a>}>
          {publicIncs.length === 0 && active.length === 0
            ? <Empty>No active incidents on the public map.</Empty>
            : <MapView height={300}
                incidents={(publicIncs.length ? publicIncs : active.map((i) => i.location || {})).map((i) => ({ lat: i.lat, lon: i.lon, label: 'Emergency — avoid area' }))} />}
        </Card>
      </div>
      <ChatBox role="citizen" title="Public safety assistant" placeholder="Is it safe to travel near the junction?" />
    </div>
  )
}
