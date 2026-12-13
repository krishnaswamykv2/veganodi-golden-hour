import { useState } from 'react'
import { Hospital as HospitalIcon, Activity, Minus, Plus } from 'lucide-react'
import { usePoll, postJSON, storageGet, storageSet, deskName, isOpenJob, nextStep, STEP_OWNER, STEP_ACTION } from '../api'
import { Card, More, Sev, Empty, Tile, Steps, Report, ScenePanel, Assistant, hazardList, GoldenHour, TriageTiles } from '../components'
import { useLive } from './live'

export default function Hospital() {
  const { live, refresh } = useLive()
  const status = usePoll('/api/hospitals/status', 4000, [])
  const [me, setMe] = useState(() => storageGet('vn_hospital', ''))
  const [busy, setBusy] = useState(false)
  const [msg, setMsg] = useState('')

  const list = status.data || []
  const mine = list.find((h) => h.name === me)
  const incoming = live.filter((i) => isOpenJob(i) && (!me || i.recommended_hospital?.name === me))
  const cap = mine?.capacity

  async function setCap(changes) {
    setBusy(true); setMsg('')
    try {
      const r = await postJSON('/api/hospitals/capacity', { name: me, by: `${me} staff`, ...changes })
      status.refresh(); refresh()
      if (r.rerouted?.length) setMsg(`${r.rerouted.length} incoming patient(s) re-routed to another hospital.`)
    } catch (e) { setMsg(e.message) } finally { setBusy(false) }
  }

  async function accept(inc) {
    setBusy(true)
    try { await postJSON('/api/advance-status', { incident_id: inc.incident_id, new_status: 'hospital_accepted', requested_by: 'hospital' }) }
    catch { /* already moved */ } finally { setBusy(false); refresh() }
  }

  return (
    <div className="page">
      <div className="page-head">
        <div><h1>Hospital</h1><p>{me ? `${incoming.length} incoming patient(s)` : 'Choose your hospital to manage capacity'}</p></div>
        <select className="field" style={{ width: 'auto', maxWidth: '100%' }} value={me} aria-label="My hospital"
          onChange={(e) => { setMe(e.target.value); storageSet('vn_hospital', e.target.value) }}>
          <option value="">All hospitals (view only)</option>
          {list.map((h) => <option key={h.name} value={h.name}>{h.name}</option>)}
        </select>
      </div>

      <div className="grid">
        <div className="c5 stack">
          {mine ? (
            <Card title="Capacity right now" icon={Activity}
              right={<span className="tiny muted">{cap?.updated_at ? `updated ${new Date(cap.updated_at * 1000).toLocaleTimeString()}` : 'not updated yet'}</span>}>
              <p className="small muted" style={{ margin: 0 }}>Ambulances are routed using this. If you cannot take a patient, new patients go elsewhere.</p>
              {mine.trauma_center && (
                <div className="row between"><b>Trauma bay</b>
                  <div className="seg">
                    <button className={cap?.trauma_bay === 'free' ? 'on good' : ''} disabled={busy} onClick={() => setCap({ trauma_bay: 'free' })}>Free</button>
                    <button className={cap?.trauma_bay === 'full' ? 'on bad' : ''} disabled={busy} onClick={() => setCap({ trauma_bay: 'full' })}>Full</button>
                  </div>
                </div>
              )}
              {mine.icu && (
                <div className="row between"><b>ICU beds free</b>
                  <div className="stepper">
                    <button disabled={busy || !cap?.icu_beds_free} onClick={() => setCap({ icu_beds_free: (cap?.icu_beds_free || 0) - 1 })} aria-label="One fewer ICU bed"><Minus size={18} /></button>
                    <b>{cap?.icu_beds_free ?? 0}</b>
                    <button disabled={busy} onClick={() => setCap({ icu_beds_free: (cap?.icu_beds_free || 0) + 1 })} aria-label="One more ICU bed"><Plus size={18} /></button>
                  </div>
                </div>
              )}
              <div className="row between"><b>Emergency department</b>
                <div className="seg">
                  <button className={cap?.er_status === 'open' ? 'on good' : ''} disabled={busy} onClick={() => setCap({ er_status: 'open' })}>Open</button>
                  <button className={cap?.er_status === 'diverting' ? 'on bad' : ''} disabled={busy} onClick={() => setCap({ er_status: 'diverting' })}>Diverting</button>
                </div>
              </div>
              {msg && <div className="notice warn">{msg}</div>}
            </Card>
          ) : (
            <Empty title="Pick your hospital">Select it at the top to set trauma bay, ICU beds and ER status.</Empty>
          )}

          <More title="All hospitals in the network">
            <div className="list">
              {list.map((h) => {
                const c = h.capacity || {}
                const bad = c.er_status === 'diverting' || c.trauma_bay === 'full' || (h.icu && !c.icu_beds_free)
                return (
                  <div key={h.name} className="item" style={{ cursor: 'default' }}>
                    <div className="grow"><div className="t">{h.name}</div>
                      <div className="s">{h.trauma_center ? `Trauma ${c.trauma_bay}` : 'No trauma centre'}{h.icu ? ` · ICU ${c.icu_beds_free} free` : ''} · ER {c.er_status}</div></div>
                    <span className={`pill ${bad ? 'warn' : 'ok'}`}>{bad ? 'Limited' : 'Available'}</span>
                  </div>
                )
              })}
            </div>
          </More>
        </div>

        <div className="c7 stack">
          {incoming.length === 0 && <Empty title="No incoming patients">{me ? `Nobody is being sent to ${me} right now.` : 'No patients in transport.'}</Empty>}
          {incoming.map((inc) => {
            const down = inc.scene?.people?.down || 0
            const hz = hazardList(inc.scene)
            const step = nextStep(inc.workflow_status)
            const dmg = inc.damage_assessment
            return (
              <Card key={inc.incident_id} className={inc.severity === 'critical' ? 'alert-edge' : ''}
                title={<><span className="desk-id">{deskName(inc)}</span> <Sev level={inc.severity} /></>} icon={HospitalIcon}
                right={!me && <span className="tiny muted">→ {inc.recommended_hospital?.name}</span>}>
                <Steps status={inc.workflow_status} />
                {step === 'hospital_accepted' && STEP_OWNER[step] === 'hospital' ? (
                  <button className="btn primary big-btn" disabled={busy} onClick={() => accept(inc)}>
                    {STEP_ACTION[step]}<small>Tell the ambulance crew you are ready</small>
                  </button>
                ) : null}
                <div className="tiles">
                  <Tile k="ETA" v={`${inc.recommended_hospital?.eta_min ?? '—'} min`} />
                  <Tile k="Needs" v={inc.recommended_hospital?.trauma_center ? (inc.recommended_hospital?.icu ? 'Trauma + ICU' : 'Trauma') : 'Emergency'} />
                  <Tile k="Patients" v={down ? `${down} on the road` : 'unknown'} tone={down >= 2 ? 'crit' : down ? 'warn' : ''} />
                  <Tile k="Ambulance" v={inc.ambulance?.id || '—'} />
                </div>
                <TriageTiles triage={inc.triage} />
                <GoldenHour gh={inc.golden_hour} />
                {inc.scene?.helmet_missing && <div className="notice warn">Rider without helmet — prepare for a head injury.</div>}
                {hz.length > 0 && <div className="notice warn">Scene hazards: {hz.join(', ')}</div>}
                {dmg?.damage_level && dmg.damage_level !== 'unknown' && <div className="small muted">Visible vehicle damage: {dmg.damage_level} (vision estimate, not a medical diagnosis)</div>}
                <More title="Dispatcher report">
                  <Report title="Dispatcher report" text={inc.reports?.dispatcher_report} />
                  <ScenePanel scene={inc.scene} role="hospital" />
                </More>
              </Card>
            )
          })}
        </div>
      </div>
      <Assistant role="hospital" title="Triage assistant" />
    </div>
  )
}
