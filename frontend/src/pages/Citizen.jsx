import { useEffect, useState } from 'react'
import { Phone, MapPin, Camera, Megaphone, Users, ExternalLink } from 'lucide-react'
import { usePoll, postJSON, getJSON, isOpenJob } from '../api'
import { Card, Empty, MapView, Assistant } from '../components'
import { useLive } from './live'

const KINDS = [
  ['accident', '🚗 Accident'],
  ['medical', '🩺 Medical'],
  ['danger', '⚠️ Danger'],
  ['fire', '🔥 Fire'],
]

/** Shrink a camera photo on the phone before upload (≤1280px JPEG). */
function shrink(file) {
  return new Promise((resolve) => {
    const img = new Image()
    img.onload = () => {
      const s = Math.min(1, 1280 / Math.max(img.width, img.height))
      const c = document.createElement('canvas')
      c.width = Math.round(img.width * s); c.height = Math.round(img.height * s)
      c.getContext('2d').drawImage(img, 0, 0, c.width, c.height)
      resolve(c.toDataURL('image/jpeg', 0.75))
    }
    img.onerror = () => resolve(null)
    img.src = URL.createObjectURL(file)
  })
}

function SOS({ onActive }) {
  const [kind, setKind] = useState('accident')
  const [stage, setStage] = useState('idle')   // idle | locating | form | sending | sent
  const [loc, setLoc] = useState(null)
  const [locNote, setLocNote] = useState('')
  const [photo, setPhoto] = useState(null)
  const [note, setNote] = useState('')
  const [callback, setCallback] = useState('')
  const [err, setErr] = useState('')
  const [sosId, setSosId] = useState(() => { try { return sessionStorage.getItem('vn_sos') } catch { return null } })
  const [st, setSt] = useState(null)
  useEffect(() => { onActive?.(stage === 'form' || stage === 'sending' || stage === 'locating') }, [stage]) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!sosId) return
    let live = true
    const tick = () => getJSON(`/api/sos/${sosId}`).then((d) => live && setSt(d)).catch(() => {})
    tick()
    const t = setInterval(tick, 3000)
    return () => { live = false; clearInterval(t) }
  }, [sosId])

  function start() {
    setErr(''); setStage('locating')
    if (!navigator.geolocation) { setLocNote('Location is not available in this browser — tap the map where you are.'); setStage('form'); return }
    navigator.geolocation.getCurrentPosition(
      (p) => { setLoc({ lat: p.coords.latitude, lon: p.coords.longitude, accuracy: p.coords.accuracy }); setLocNote(''); setStage('form') },
      () => { setLocNote('Could not read your location (phones need https for GPS) — tap the map where you are.'); setStage('form') },
      { enableHighAccuracy: true, timeout: 8000 })
  }

  async function send() {
    if (!loc) { setErr('Tap the map to mark where you are.'); return }
    setStage('sending'); setErr('')
    try {
      const r = await postJSON('/api/sos', { kind, lat: loc.lat, lon: loc.lon, accuracy_m: loc.accuracy || null, note, callback, photo })
      setSosId(r.sos_id); try { sessionStorage.setItem('vn_sos', r.sos_id) } catch { /* ignore */ }
      setStage('sent')
    } catch (e) { setErr(e.message); setStage('form') }
  }

  const call112 = <a className="btn block call-112" href="tel:112"><Phone size={18} /> Call 112 (emergency)</a>

  if (sosId && st) {
    const tone = st.status === 'rejected' ? 'crit' : st.status === 'confirmed' ? '' : 'warn'
    return (
      <Card title="Your SOS" icon={Megaphone}>
        <div className={`notice ${tone}`} style={{ fontSize: 16 }}><b>{st.message}</b>{st.progress ? <div>{st.progress}</div> : null}</div>
        {call112}
        <button className="btn ghost" onClick={() => { setSosId(null); setSt(null); setStage('idle'); try { sessionStorage.removeItem('vn_sos') } catch { /* ignore */ } }}>Send a new SOS</button>
      </Card>
    )
  }

  return (
    <Card title="Emergency SOS" icon={Megaphone}>
      {stage === 'idle' && (
        <div className="sos-wrap">
          <div className="kinds">{KINDS.map(([k, t]) => <button key={k} className={kind === k ? 'on' : ''} onClick={() => setKind(k)}>{t}</button>)}</div>
          <button className="sos-btn" onClick={start}>SOS<small>Send to control room</small></button>
          <p className="small muted" style={{ textAlign: 'center', margin: 0 }}>Sends your location to the VegaNodi control room. A person checks it and dispatches help. For life-threatening emergencies also call 112.</p>
          {call112}
        </div>
      )}
      {stage === 'locating' && <div className="notice">Finding your location…</div>}
      {(stage === 'form' || stage === 'sending') && (
        <div className="stack">
          {locNote && <div className="notice warn">{locNote}</div>}
          <MapView height={240} pick={loc} onPick={(p) => setLoc({ ...p, accuracy: null })} fitKey={loc ? 'loc' : 'none'} />
          <div className="tiny muted"><MapPin size={13} /> {loc ? `${loc.lat.toFixed(5)}, ${loc.lon.toFixed(5)}${loc.accuracy ? ` (±${Math.round(loc.accuracy)} m)` : ''} · tap the map to adjust` : 'Tap the map to mark your location'}</div>
          <div>
            <label className="lbl">What is happening? (optional)</label>
            <textarea className="field" maxLength={280} value={note} onChange={(e) => setNote(e.target.value)} placeholder="e.g. bike accident, one person not moving" />
          </div>
          <div className="two">
            <label className="btn block"><Camera size={17} /> {photo ? 'Photo added ✓' : 'Add a photo (optional)'}
              <input type="file" accept="image/*" capture="environment" hidden onChange={async (e) => e.target.files?.[0] && setPhoto(await shrink(e.target.files[0]))} />
            </label>
            <input className="field" inputMode="tel" value={callback} onChange={(e) => setCallback(e.target.value)} placeholder="Phone for a call back (optional)" />
          </div>
          {err && <div className="notice crit">{err}</div>}
          <button className="btn danger big-btn" disabled={stage === 'sending'} onClick={send}>
            {stage === 'sending' ? 'Sending…' : `Send ${KINDS.find(([k]) => k === kind)[1]} SOS`}
          </button>
          <button className="btn ghost" onClick={() => setStage('idle')}>Cancel</button>
          {call112}
        </div>
      )}
    </Card>
  )
}

export default function Citizen() {
  const { live } = useLive()
  const [sosActive, setSosActive] = useState(false)
  const pub = usePoll('/api/public-incidents', 5000, { ok: false, incidents: [] })
  const active = live.filter(isOpenJob)
  const publicIncs = (pub.data?.incidents || []).filter((i) => i.status === 'confirmed')
  const pts = publicIncs.length ? publicIncs : active.map((i) => i.location || {})
  const deskMap = `${window.location.protocol}//${window.location.hostname}:8100/map`
  return (
    <div className="page">
      <div className="page-head"><div><h1>Public safety</h1><p>Alerts near you and emergency SOS</p></div></div>
      <div className="grid">
        <div className="c5 stack"><SOS onActive={setSosActive} /></div>
        <div className="c7 stack">
          <Card title="Alerts near you" icon={Users}>
            {active.length === 0 ? <Empty title="All clear">Roads are under normal monitoring.</Empty> :
              active.map((inc) => (
                <div key={inc.incident_id} className="notice warn">
                  <b>Emergency response in progress</b>
                  <div>{inc.reports?.citizen_alert || 'An incident has been reported nearby. Emergency services are responding. Please keep the road clear.'}</div>
                </div>
              ))}
          </Card>
          <Card title="Areas to avoid" icon={MapPin}
            right={<a className="btn sm ghost" href={deskMap} target="_blank" rel="noreferrer"><ExternalLink size={14} /> Public map</a>}>
            {pts.length ? <MapView height={300} incidents={pts.map((i) => ({ lat: i.lat, lon: i.lon, label: 'Emergency — avoid area' }))} />
              : <Empty>No active incidents on the public map.</Empty>}
          </Card>
        </div>
      </div>
      {!sosActive && <Assistant role="citizen" title="Public safety assistant" placeholder="Is it safe to travel near the junction?" />}
    </div>
  )
}
