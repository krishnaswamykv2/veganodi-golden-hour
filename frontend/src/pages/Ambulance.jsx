import { useState } from 'react'
import { Truck, Navigation, Phone, Hospital as HospitalIcon } from 'lucide-react'
import { usePoll, postJSON, nextStep, STEP_OWNER, STEP_ACTION, isOpenJob, deskName, minutesAgo, storageGet, storageSet } from '../api'
import { Card, More, Sev, Empty, Tile, Steps, Report, ScenePanel, HospitalMap, Assistant, hazardList, stepText, GoldenHour, TriageTiles } from '../components'
import { useLive } from './live'

const NEXT_HINT = {
  ambulance_accepted: 'Tell the desk you are taking this job',
  en_route_to_scene: 'Start driving to the incident',
  arrived_at_scene: 'Tap when you reach the patient',
  en_route_to_hospital: 'Patient on board, leaving for hospital',
  pending_hospital_accept: 'Ask the hospital to get ready',
  arrived_at_hospital: 'Tap when the patient is handed over',
}

export default function Ambulance() {
  const { live, offline, refresh } = useLive()
  const drivers = usePoll('/api/drivers', 60000, [])
  const [me, setMe] = useState(() => storageGet('vn_ambulance', 'all'))
  const [sel, setSel] = useState(null)
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')

  const mine = live.filter((i) => isOpenJob(i) && (me === 'all' || i.ambulance?.id === me))
  const job = mine.find((i) => i.incident_id === sel) || mine[0]
  const done = live.filter((i) => !isOpenJob(i) && (me === 'all' || i.ambulance?.id === me)).slice(0, 5)

  const step = job ? nextStep(job.workflow_status) : null
  const canAct = job && step && STEP_OWNER[step] === 'ambulance' && !job.closed
  const goingToScene = job && ['pending_ambulance_accept', 'ambulance_accepted', 'en_route_to_scene'].includes(job.workflow_status)
  const dest = job ? (goingToScene ? job.location : job.recommended_hospital) : null
  const down = job?.scene?.people?.down || 0
  const hz = hazardList(job?.scene)

  async function act() {
    setBusy(true); setErr('')
    try { await postJSON('/api/advance-status', { incident_id: job.incident_id, new_status: step, requested_by: 'ambulance' }) }
    catch (e) { if (e.status !== 409) setErr(e.message) }
    finally { setBusy(false); refresh() }
  }

  return (
    <div className="page">
      <div className="page-head">
        <div>
          <h1>Ambulance</h1>
          <p>{mine.length ? `${mine.length} active job${mine.length > 1 ? 's' : ''}` : 'Standing by'}</p>
        </div>
        <select className="field" style={{ width: 'auto' }} value={me} aria-label="My ambulance"
          onChange={(e) => { setMe(e.target.value); storageSet('vn_ambulance', e.target.value) }}>
          <option value="all">All ambulances</option>
          {(drivers.data || []).map((d) => <option key={d.id} value={d.id}>{d.id} · {d.vehicle_no}</option>)}
        </select>
      </div>

      {!job && <Empty title={offline ? 'Cannot reach the server' : 'No active job'}>{offline ? 'Start server.py on port 8000.' : 'New jobs appear here as soon as the Control Station dispatches them.'}</Empty>}

      {mine.length > 1 && (
        <div className="row">
          {mine.map((i) => (
            <button key={i.incident_id} className={`btn sm ${i === job ? 'primary' : ''}`} onClick={() => setSel(i.incident_id)}>
              {deskName(i)} · {i.severity}
            </button>
          ))}
        </div>
      )}

      {job && (
        <div className="grid">
          <div className="c7 stack">
            <Card className={job.severity === 'critical' ? 'alert-edge' : ''}
              title={<><span className="desk-id">{deskName(job)}</span> <Sev level={job.severity} /></>}
              right={<span className="tiny muted">{job.sos ? `🆘 SOS (${job.sos.kind}) · ` : ''}{minutesAgo(job.timestamp)}</span>}>
              <Steps status={job.workflow_status} />

              {canAct ? (
                <button className="btn primary big-btn" disabled={busy} onClick={act}>
                  {STEP_ACTION[step]}<small>{NEXT_HINT[step]}</small>
                </button>
              ) : step === 'hospital_accepted' ? (
                <div className="notice">Waiting for {job.recommended_hospital?.name} to accept the patient…</div>
              ) : !step ? <div className="notice">Job complete.</div> : null}
              {err && <div className="notice crit">{err}</div>}

              <div className="tiles">
                <Tile k={goingToScene ? 'Go to' : 'Take patient to'} v={goingToScene ? 'Incident location' : job.recommended_hospital?.name} />
                <Tile k="Hospital ETA" v={`${job.recommended_hospital?.eta_min ?? '—'} min`} />
                <Tile k="People down" v={down || '—'} tone={down >= 2 ? 'crit' : down ? 'warn' : ''} />
                <Tile k="Hazards" v={hz.length ? hz.join(', ') : 'none reported'} tone={hz.length ? 'warn' : ''} />
              </div>
              <TriageTiles triage={job.triage} />
              <GoldenHour gh={job.golden_hour} />
              {down >= 2 && <div className="notice crit">{down} people on the road — ask the desk for a second ambulance if needed.</div>}
              {job.scene?.helmet_missing && <div className="notice warn">Two-wheeler rider without helmet — expect a head injury.</div>}

              <div className="two">
                <a className="btn block" target="_blank" rel="noreferrer"
                  href={dest?.lat ? `https://www.google.com/maps/dir/?api=1&destination=${dest.lat},${dest.lon}` : '#'}>
                  <Navigation size={17} /> Navigate
                </a>
                <a className="btn block" href={`tel:${job.ambulance?.phone || ''}`}><Phone size={17} /> {job.ambulance?.id} · {job.ambulance?.name}</a>
              </div>
            </Card>

            <More title="Dispatcher report and scene">
              <Report title="Dispatcher report" text={job.reports?.dispatcher_report} />
              <ScenePanel scene={job.scene} role="ambulance" />
              {job.sos?.note && <Report title="Caller's message" text={job.sos.note} />}
            </More>
          </div>

          <div className="c5 stack">
            <Card title="Route and nearby hospitals" icon={HospitalIcon}>
              <HospitalMap incidentId={job.incident_id} compact
                ambulance={job.current_ambulance_pos ? { ...job.current_ambulance_pos, label: job.ambulance?.vehicle_no } : null} />
            </Card>
          </div>
        </div>
      )}

      {done.length > 0 && (
        <More title={`Completed jobs (${done.length})`}>
          <div className="list">
            {done.map((i) => (
              <div key={i.incident_id} className="item" style={{ cursor: 'default' }}>
                <Truck size={18} />
                <div className="grow"><div className="t">{deskName(i)} → {i.recommended_hospital?.name}</div>
                  <div className="s">{i.closed ? 'Closed by Control Station' : stepText(i.workflow_status)}</div></div>
              </div>
            ))}
          </div>
        </More>
      )}
      <Assistant role="ambulance" title="EMS assistant" />
    </div>
  )
}
