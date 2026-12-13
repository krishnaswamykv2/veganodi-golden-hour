import { useEffect, useState } from 'react'
import { Siren, LogOut, FileText, ClipboardCheck, StickyNote, MapPin, Camera, FileDown, Sparkles } from 'lucide-react'
import { usePoll, postJSON, getJSON, policeHeaders, policeSession, storageSet, deskName, minutesAgo, fmtTime } from '../api'
import { Card, More, Sev, Empty, Tile, Report, ScenePanel, EvidenceGallery, HitAndRunBanner, MapView, Legend, Assistant, hitAndRunText } from '../components'
import { useLive } from './live'

const NEXT = {
  open: { label: 'Assign nearest patrol', hint: 'Sends the closest free police car' },
  patrol_assigned: { label: 'Patrol on scene', hint: 'Tap when the patrol reaches the location', to: 'on_scene' },
  on_scene: { label: 'Evidence collected', hint: 'Photos, witnesses and belongings recorded', to: 'evidence_collected' },
  evidence_collected: { label: 'File report', hint: 'Needs an approved report below', to: 'report_filed' },
  report_filed: { label: 'Close case', hint: 'Nothing left to do on scene', to: 'closed' },
}

function Login({ onDone }) {
  const s = policeSession()
  const [key, setKey] = useState(s.key)
  const [officer, setOfficer] = useState(s.officer)
  const [err, setErr] = useState('')
  async function submit(e) {
    e.preventDefault()
    setErr('')
    try {
      await getJSON('/api/police/cases', { 'X-Police-Key': key })
      storageSet('vn_police_key', key); storageSet('vn_officer', officer.trim() || 'Officer')
      onDone()
    } catch (er) { setErr(er.status === 401 ? 'Wrong police key' : 'Server not reachable') }
  }
  return (
    <div className="page" style={{ maxWidth: 440 }}>
      <Card title="Police sign-in" icon={Siren}>
        <p className="muted small" style={{ margin: 0 }}>Case files, evidence and number plates are for police only.</p>
        <form className="stack" onSubmit={submit}>
          <div><label className="lbl">Officer name and badge</label>
            <input className="field" value={officer} onChange={(e) => setOfficer(e.target.value)} placeholder="SI R. Kumar · 1234" required /></div>
          <div><label className="lbl">Police key</label>
            <input className="field" type="password" value={key} onChange={(e) => setKey(e.target.value)} placeholder="police-demo" required /></div>
          {err && <div className="notice crit">{err}</div>}
          <button className="btn primary big-btn">Sign in</button>
        </form>
      </Card>
    </div>
  )
}

export default function Police() {
  const [authed, setAuthed] = useState(() => !!policeSession().key)
  if (!authed) return <Login onDone={() => setAuthed(true)} />
  return <PoliceDesk onLogout={() => { storageSet('vn_police_key', ''); setAuthed(false) }} />
}

function PoliceDesk({ onLogout }) {
  const { live } = useLive()
  const cases = usePoll('/api/police/cases', 2000, {}, policeHeaders())
  const [sel, setSel] = useState(null)
  useEffect(() => { if (cases.error && String(cases.error).startsWith('401')) onLogout() }, [cases.error]) // eslint-disable-line react-hooks/exhaustive-deps

  const rows = live.map((i) => ({ inc: i, c: cases.data?.[i.incident_id] })).filter((r) => r.c)
  rows.sort((a, b) => (a.c.status === 'closed') - (b.c.status === 'closed') || b.c.opened_at - a.c.opened_at)
  const cur = rows.find((r) => r.c.case_no === sel) || rows[0]
  const officer = policeSession().officer

  return (
    <div className="page">
      <div className="page-head">
        <div><h1>Police</h1><p>{rows.filter((r) => r.c.status !== 'closed').length} open case(s) · signed in as {officer}</p></div>
        <button className="btn sm ghost" onClick={onLogout}><LogOut size={15} /> Sign out</button>
      </div>
      {!rows.length && <Empty title="No cases">A case opens automatically when the Control Station dispatches an incident.</Empty>}
      {rows.length > 0 && (
        <div className="grid">
          <div className="c4 stack">
            <div className="list">
              {rows.map(({ inc, c }) => (
                <button key={c.case_no} className={`item ${cur?.c.case_no === c.case_no ? 'sel' : ''}`} onClick={() => setSel(c.case_no)}>
                  <div className="grow">
                    <div className="t"><span className="mono">{c.case_no}</span><Sev level={inc.severity} /></div>
                    <div className="s">{deskName(inc)} · {c.status_label}{inc.scene?.hit_and_run ? ' · ⚠ hit-and-run' : ''}{inc.sos ? ' · 🆘 SOS' : ''}</div>
                  </div>
                </button>
              ))}
            </div>
          </div>
          <div className="c8">{cur && <CaseFile key={cur.c.case_no} inc={cur.inc} c={cur.c} refresh={cases.refresh} />}</div>
        </div>
      )}
      <Assistant role="police" title="Police assistant" />
    </div>
  )
}

function CaseFile({ inc, c, refresh }) {
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState('')
  const [note, setNote] = useState('')
  const [ticks, setTicks] = useState({})   // optimistic checklist state until the server confirms
  const [draft, setDraft] = useState(c.report?.text || c.draft?.text || '')
  useEffect(() => { if (!draft && (c.report?.text || c.draft?.text)) setDraft(c.report?.text || c.draft?.text) }, [c.draft?.text, c.report?.text]) // eslint-disable-line react-hooks/exhaustive-deps

  const serverTicks = JSON.stringify(c.checklist_items.map((x) => x.done))
  useEffect(() => {   // drop optimistic ticks once the server agrees
    setTicks((t) => Object.fromEntries(Object.entries(t).filter(([k, v]) => c.checklist_items.find((x) => x.key === k)?.done !== v)))
  }, [serverTicks]) // eslint-disable-line react-hooks/exhaustive-deps

  const base = `/api/police/cases/${encodeURIComponent(c.case_no)}`
  async function call(path, body = {}) {
    setBusy(true); setErr('')
    try { const r = await postJSON(base + path, body, policeHeaders()); refresh(); return r }
    catch (e) { setErr(e.message) } finally { setBusy(false) }
  }
  const nx = NEXT[c.status]
  const approved = !!c.report?.approved_by
  const blocked = c.status === 'evidence_collected' && !approved
  const idx = c.statuses.indexOf(c.status)
  const unit = c.unit
  const key = policeSession().key

  return (
    <div className="stack">
      <Card title={<><span className="mono">{c.case_no}</span> <Sev level={inc.severity} /></>}
        right={<span className="pill accent">{c.status_label}</span>}>
        <div className="row tiny muted">{deskName(inc)} · opened {minutesAgo(c.opened_at)} · {inc.city || ''} {inc.zone || ''}{inc.sos ? ` · 🆘 citizen SOS (${inc.sos.kind})` : ''}</div>
        <div className="steps">{c.statuses.map((s, i) => <i key={s} className={i < idx ? 'done' : i === idx ? 'now' : ''} />)}</div>
        <HitAndRunBanner scene={inc.scene} />
        {nx && (
          <button className="btn primary big-btn" disabled={busy || blocked}
            onClick={() => (c.status === 'open' ? call('/assign') : call('/status', { status: nx.to }))}>
            {blocked ? 'Approve the report to file it' : nx.label}<small>{nx.hint}</small>
          </button>
        )}
        {err && <div className="notice crit">{err}</div>}
        <div className="tiles">
          <Tile k="Patrol" v={unit ? `${unit.id}` : 'not assigned'} />
          <Tile k="Patrol ETA" v={unit ? (c.status === 'patrol_assigned' ? `${unit.eta_min} min` : 'on scene') : '—'} />
          <Tile k="Ambulance" v={inc.ambulance?.id ? `${inc.ambulance.id} · ${inc.workflow_status?.replace(/_/g, ' ')}` : '—'} />
          <Tile k="People down" v={inc.scene?.people?.down ?? '—'} tone={(inc.scene?.people?.down || 0) >= 1 ? 'warn' : ''} />
        </div>
        {inc.scene?.hit_and_run && <div className="notice crit">Patrol lookout: {hitAndRunText(inc.scene.hit_and_run)}.</div>}
      </Card>

      <div className="two">
        <Card title="Location" icon={MapPin}>
          <MapView height={240} fitKey={c.case_no}
            incidents={[{ lat: inc.location?.lat, lon: inc.location?.lon, label: c.case_no, sos: !!inc.sos }]}
            patrols={c.unit_position ? [{ ...c.unit_position, label: unit?.id }] : []}
            ambulances={inc.current_ambulance_pos ? [{ ...inc.current_ambulance_pos, label: inc.ambulance?.id }] : []} />
          <Legend items={[['incident', 'Incident'], ['patrol', 'Patrol'], ['ambulance', 'Ambulance']]} />
        </Card>
        <Card title={`Evidence (${(inc.evidence || []).length || (inc.photo_path ? 1 : 0)})`} icon={Camera}>
          <EvidenceGallery inc={inc} />
          <ScenePanel scene={inc.scene} role="police" incidentId={inc.incident_id} />
        </Card>
      </div>

      <div className="two">
        <Card title="Scene checklist" icon={ClipboardCheck}>
          {c.checklist_items.map((it) => (
            <label key={it.key} className={`check ${(ticks[it.key] ?? it.done) ? 'done' : ''}`}>
              <input type="checkbox" checked={ticks[it.key] ?? it.done} disabled={c.status === 'closed'}
                onChange={async (e) => {
                  const done = e.target.checked
                  setTicks((t) => ({ ...t, [it.key]: done }))
                  const r = await call('/checklist', { item: it.key, done })
                  if (!r) setTicks((t) => { const n = { ...t }; delete n[it.key]; return n })   // failed: show server state
                }} />
              <span>{it.label}</span>{it.by && <span className="by">{it.by}</span>}
            </label>
          ))}
        </Card>
        <Card title="Officer notes" icon={StickyNote}>
          <div className="list">
            {c.notes.length === 0 && <div className="muted small">No notes yet.</div>}
            {c.notes.map((n, i) => <div key={i} className="report"><h4>{fmtTime(n.at)} · {n.by}</h4><p>{n.text}</p></div>)}
          </div>
          {c.status !== 'closed' && (
            <form className="row" onSubmit={async (e) => { e.preventDefault(); if (note.trim()) { await call('/notes', { text: note }); setNote('') } }}>
              <input className="field" style={{ flex: 1 }} value={note} onChange={(e) => setNote(e.target.value)} placeholder="Add a note (witness, lane, tow truck…)" />
              <button className="btn" disabled={busy || !note.trim()}>Add</button>
            </form>
          )}
        </Card>
      </div>

      <Card title="Preliminary accident report" icon={FileText}
        right={<a className="btn sm" target="_blank" rel="noreferrer" href={`${base}/pdf?key=${encodeURIComponent(key)}`}><FileDown size={15} /> PDF</a>}>
        {approved ? (
          <>
            <div className="notice">Approved by {c.report.approved_by} · {fmtTime(c.report.approved_at)}</div>
            <pre className="report" style={{ margin: 0, whiteSpace: 'pre-wrap', fontSize: 13 }}>{c.report.text}</pre>
          </>
        ) : (
          <>
            <p className="small muted" style={{ margin: 0 }}>The AI writes a draft from recorded facts only. It never assigns fault. Edit it, then approve.</p>
            <button className="btn" disabled={busy} onClick={async () => { const r = await call('/draft'); if (r?.draft?.text) setDraft(r.draft.text) }}>
              <Sparkles size={16} /> {c.draft ? 'Regenerate draft' : 'Generate AI draft'}
            </button>
            {(c.draft || draft) && (
              <>
                {c.draft?.source && <span className="tiny muted">Source: {c.draft.source}</span>}
                <textarea className="field textarea-report" value={draft} onChange={(e) => setDraft(e.target.value)} />
                <div className="row">
                  <button className="btn" disabled={busy} onClick={() => call('/draft/save', { text: draft })}>Save draft</button>
                  <button className="btn primary" disabled={busy || !draft.trim()} onClick={() => call('/approve', { text: draft })}>Approve as {policeSession().officer}</button>
                </div>
              </>
            )}
          </>
        )}
      </Card>

      <More title="System police report and timeline">
        <Report title="System police report" text={inc.reports?.police_report} />
        <div className="list">
          {c.history.map((h, i) => <div key={i} className="small"><span className="muted">{fmtTime(h.at)}</span> · {h.status.replace(/_/g, ' ')} · {h.by}</div>)}
        </div>
      </More>
    </div>
  )
}
