import { useEffect, useState } from 'react'
import { Map, Zap, RotateCcw, Camera, Activity, Cpu, ListTree, Radar } from 'lucide-react'
import { usePoll, postJSON, isOpenJob, deskName, fmtTime, minutesAgo } from '../api'
import { Card, More, Sev, Empty, Stat, MapView, Legend, ActivityList, Evidence, Assistant, stepText } from '../components'
import { useLive } from './live'

function LiveFeed() {
  const [mode, setMode] = useState('stream')
  const [tick, setTick] = useState(0)
  useEffect(() => {
    if (mode !== 'poll') return
    const t = setInterval(() => setTick((x) => x + 1), 400)
    return () => clearInterval(t)
  }, [mode])
  return (
    <div className="feed">
      {mode === 'stream'
        ? <img src="/api/live-stream" alt="Live camera" onError={() => setMode('poll')} />
        : <img src={`/api/latest-frame?t=${tick}`} alt="Live camera" />}
      <span className="pill crit tag pulse">● LIVE</span>
    </div>
  )
}

function LatestEvidence() {
  const { data: d } = usePoll('/api/latest-evidence', 3000)
  if (!d?.incident_id) return <Empty title="No evidence yet">Poles upload a snapshot over WiFi when they detect a crash. No continuous video is streamed.</Empty>
  return (
    <div className="feed">
      <Evidence src={`/api/evidence/${d.file}`} />
      <span className="pill info tag">Evidence</span>
      <span className="cap">{d.device_id ? `${d.device_id} · ` : ''}{d.city ? `${d.city}/${d.zone} · ` : ''}{d.timestamp}{d.count > 1 ? ` · ${d.count} photos` : ''}</span>
    </div>
  )
}

export default function CommandCenter() {
  const { live: all } = useLive()
  const status = usePoll('/api/status', 1000, { pairs: [] })
  const tele = usePoll('/api/system-telemetry', 6000)
  const log = usePoll('/api/activity-log?limit=60', 2000, [])
  const ledger = usePoll('/api/ledger?limit=12', 4000, [])
  const hosp = usePoll('/api/hospitals/status', 6000, [])
  const patrols = usePoll('/api/patrols', 2500, [])
  const cam = usePoll('/api/camera-status', 3000, { live: false })
  const [busy, setBusy] = useState('')

  const live = all.filter(isOpenJob)
  const limited = (hosp.data || []).filter((h) => h.capacity?.er_status === 'diverting' || h.capacity?.trauma_bay === 'full' || (h.icu && !h.capacity?.icu_beds_free))
  const pairs = status.data?.pairs || []
  const top = pairs.reduce((m, p) => (p.risk > (m?.risk ?? -1) ? p : m), null)

  async function run(kind) {
    if (kind === 'reset' && !confirm('Reset the whole demo (both servers)?')) return
    setBusy(kind)
    try { await postJSON(kind === 'reset' ? '/api/reset-demo' : '/api/force-collision', {}) } finally { setBusy('') }
  }

  return (
    <div className="page">
      <div className="page-head">
        <div><h1>Command Center</h1><p>What is happening right now, across every responder</p></div>
        <div className="row">
          <button className="btn sm" onClick={() => run('force')} disabled={busy === 'force'}><Zap size={15} /> Simulate collision</button>
          <button className="btn sm ghost" onClick={() => run('reset')} disabled={busy === 'reset'}><RotateCcw size={15} /> Reset demo</button>
        </div>
      </div>

      <div className="strip">
        <Stat label="Live incidents" value={live.length} tone={live.length ? 'crit' : 'ok'} />
        <Stat label="Ambulances on a job" value={new Set(live.map((i) => i.ambulance?.id)).size} tone="info" />
        <Stat label="Patrols out" value={(patrols.data || []).length} />
        <Stat label="Hospitals limited" value={limited.length} tone={limited.length ? 'warn' : ''} />
        <Stat label="Highest live risk" value={top ? top.risk.toFixed(2) : '0.00'} tone={top?.tier === 'critical' ? 'crit' : top?.tier === 'elevated' ? 'warn' : ''} />
      </div>

      <div className="grid">
        <div className="c8 stack">
          <Card title="Live map" icon={Map}>
            <MapView height={440}
              incidents={live.map((i) => ({ lat: i.location?.lat, lon: i.location?.lon, sos: !!i.sos, label: `${deskName(i)} · ${i.severity}` }))}
              ambulances={live.map((i) => ({ ...i.current_ambulance_pos, label: `${i.ambulance?.id} · ${stepText(i.workflow_status)}` }))}
              patrols={(patrols.data || []).map((p) => ({ ...p, label: `${p.id} · ${p.status.replace(/_/g, ' ')}` }))}
              hospitals={(hosp.data || []).map((h) => ({ ...h, suitable: !limited.includes(h),
                chosen: live.some((i) => i.recommended_hospital?.name === h.name), reason: limited.includes(h) ? 'limited capacity' : null }))} />
            <Legend items={[['incident', 'Incident'], ['sos', 'SOS'], ['ambulance', 'Ambulance'], ['patrol', 'Police patrol'], ['chosen', 'Receiving hospital'], ['bad', 'Hospital limited']]} />
          </Card>
        </div>
        <div className="c4 stack">
          <Card title="Live incidents" icon={Radar}>
            {live.length === 0 ? <Empty title="All quiet">Nothing has been dispatched.</Empty> : (
              <div className="list">
                {live.map((i) => (
                  <div key={i.incident_id} className="item" style={{ cursor: 'default' }}>
                    <div className="grow">
                      <div className="t"><span className="desk-id">{deskName(i)}</span><Sev level={i.severity} />
                        {i.scene?.hit_and_run && <span className="pill crit">Hit-and-run</span>}
                        {i.sos && <span className="pill warn">SOS</span>}</div>
                      <div className="s">{stepText(i.workflow_status)} · {i.ambulance?.id} → {i.recommended_hospital?.name}</div>
                      <div className="s">{minutesAgo(i.timestamp)}</div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </Card>
          <Card title={cam.data?.live ? 'Live camera' : 'Latest evidence'} icon={Camera}>
            {cam.data?.live ? <LiveFeed /> : <LatestEvidence />}
          </Card>
        </div>
      </div>

      <More title="System activity" open>
        <ActivityList entries={log.data} max={25} />
      </More>
      <More title="Risk monitor (camera node)">
        {pairs.length === 0 ? <Empty>No interacting objects in view.</Empty> : (
          <div className="list">{pairs.slice(0, 6).map((p, i) => (
            <div key={i} className="small">{p.class_a} #{p.object_a} ↔ {p.class_b} #{p.object_b} · risk {p.risk} · TTC {p.ttc}s · {p.tier}</div>))}</div>
        )}
        <div className="scene-h"><ListTree size={13} /> Recent near-misses</div>
        {(ledger.data || []).length === 0 ? <div className="muted small">None logged.</div> :
          (ledger.data || []).map((r, i) => <div key={i} className="small">{fmtTime(r.timestamp)} · {r.class_a} ↔ {r.class_b} · {Number(r.risk_score).toFixed(2)} · {r.tier}</div>)}
      </More>
      <More title="System telemetry">
        {tele.data ? (
          <dl className="kv">
            <dt><Cpu size={13} /> Camera node</dt><dd>{tele.data.camera_node.id} · {tele.data.camera_node.status}</dd>
            <dt>Calibration</dt><dd>{tele.data.camera_node.calibration}</dd>
            <dt>Perception</dt><dd>{tele.data.perception_engine.model}</dd>
            <dt>Risk engine</dt><dd>{tele.data.risk_engine.mode}</dd>
            <dt><Activity size={13} /> Signals</dt><dd>{tele.data.traffic_signal_system.status}</dd>
          </dl>
        ) : <div className="muted small">Not available.</div>}
      </More>
      <Assistant role="command" title="Mission Control assistant" />
    </div>
  )
}
