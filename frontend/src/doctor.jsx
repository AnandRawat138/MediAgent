import React, { useEffect, useState } from 'react'
import { api } from './api.js'
import { ErrorLine, Panel, RISK, RiskBadge, useAction, useData } from './ui.jsx'

function ReviewCard({ report, onDone }) {
  const [risk, setRisk] = useState(report.ai_risk ?? 0)
  const [note, setNote] = useState('')
  const { run, error, busy } = useAction(onDone)
  const decide = (decision) => run(() => api(`/reports/${report.id}/review`, {
    method: 'POST', body: { decision, note, reviewed_risk: decision === 'REVISED' ? Number(risk) : null },
  }))
  return (
    <li className="card">
      <div className="row between"><strong>{report.filename}</strong><RiskBadge value={report.ai_risk} /></div>
      <p>{report.analysis?.summary}</p>
      <ul>{report.analysis?.findings?.map((f, i) => <li key={i}>{f}</li>)}</ul>
      <p className="muted">Suggested by {report.model}. Check it against the source report before relying on it.</p>
      <label>Your note<input value={note} onChange={(e) => setNote(e.target.value)} /></label>
      <div className="row">
        <button disabled={busy} onClick={() => decide('ACCEPTED')}>Accept</button>
        <label className="inline">Revise to
          <select value={risk} onChange={(e) => setRisk(e.target.value)}>
            {RISK.map((name, i) => <option key={name} value={i}>{name}</option>)}
          </select></label>
        <button className="secondary" disabled={busy} onClick={() => decide('REVISED')}>Revise</button>
        <button className="danger" disabled={busy} onClick={() => decide('REJECTED')}>Reject</button>
      </div>
      <ErrorLine error={error} />
    </li>
  )
}

function ReviewQueue({ live }) {
  const { data, error, reload } = useData('/review-queue')
  useEffect(() => { reload() }, [live, reload])
  return (
    <Panel title="Reports awaiting your review (highest suggested risk first)" wide>
      <ErrorLine error={error} />
      {!data?.length && <p className="muted">No reports are waiting.</p>}
      <ul className="cards">{data?.map((r) => <ReviewCard key={r.id} report={r} onDone={reload} />)}</ul>
    </Panel>
  )
}

function Patients({ session }) {
  const { data } = useData(`/tenants/${session.tenant_id}/doctors`)
  const [patient, setPatient] = useState('')
  const [form, setForm] = useState({ medication: '', dosage: '', instructions: '' })
  const [done, setDone] = useState(null)
  const { run, error, busy } = useAction(setDone)
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value })
  return (
    <Panel title="Write a prescription">
      <p className="muted">{data?.length ?? 0} doctors at your hospital. You can prescribe only for patients in its care.</p>
      <label>Patient ID<input inputMode="numeric" value={patient} onChange={(e) => setPatient(e.target.value)} /></label>
      <label>Medication<input value={form.medication} onChange={set('medication')} /></label>
      <label>Dosage<input value={form.dosage} onChange={set('dosage')} /></label>
      <label>Instructions<input value={form.instructions} onChange={set('instructions')} /></label>
      <button disabled={busy || !patient || !form.medication}
        onClick={() => run(() => api('/prescriptions', { method: 'POST', body: { ...form, patient_id: Number(patient) } }))}>Prescribe</button>
      <ErrorLine error={error} />
      {done && <p className="ok">Prescription #{done.id} created. Pharmacy sourcing has started.</p>}
    </Panel>
  )
}

function Schedule({ live }) {
  const { data, reload } = useData('/appointments/mine')
  useEffect(() => { reload() }, [live, reload])
  return (
    <Panel title="My appointments">
      {!data?.length && <p className="muted">No appointments booked.</p>}
      <ul className="list">{data?.map((a) => <li key={a.id}><span>{new Date(a.slot_start).toLocaleString()}</span><em>Patient #{a.patient_id}</em></li>)}</ul>
    </Panel>
  )
}

export function DoctorDashboard({ session, live }) {
  return (
    <>
      <ReviewQueue live={live} />
      <Patients session={session} />
      <Schedule live={live} />
    </>
  )
}
