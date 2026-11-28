import React, { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'
import { ErrorLine, HospitalPicker, Panel, RiskBadge, useAction, useData } from './ui.jsx'

function Countdown({ until, onDone }) {
  const [left, setLeft] = useState(() => new Date(until) - Date.now())
  useEffect(() => {
    const t = setInterval(() => {
      const ms = new Date(until) - Date.now()
      setLeft(ms)
      if (ms <= 0) { clearInterval(t); onDone?.() }
    }, 1000)
    return () => clearInterval(t)
  }, [until, onDone])
  const s = Math.max(0, Math.floor(left / 1000))
  return <strong>{Math.floor(s / 60)}:{String(s % 60).padStart(2, '0')}</strong>
}

function BedBooking({ live }) {
  const [tenant, setTenant] = useState(null)
  const beds = useData(tenant ? `/tenants/${tenant}/beds?status=AVAILABLE&limit=24` : null)
  const mine = useData('/bookings/mine')
  useEffect(() => { mine.reload(); beds.reload() }, [live]) // eslint-disable-line react-hooks/exhaustive-deps
  const after = useCallback(() => { mine.reload(); beds.reload() }, [mine, beds])
  const { run, error, busy } = useAction(after)
  const hold = mine.data?.find((b) => b.status === 'TEMPORARILY_LOCKED')
  return (
    <Panel title="Reserve a hospital bed" wide>
      <HospitalPicker value={tenant} onChange={setTenant} />
      <ErrorLine error={error} />
      {hold && (
        <div className="callout">
          <p>Bed #{hold.bed_id} is held for you. Time left: <Countdown until={hold.expires_at} onDone={after} /></p>
          <button disabled={busy} onClick={() => run(() => api(`/bookings/${hold.id}/confirm`, { method: 'POST' }))}>Confirm reservation</button>
          <button className="secondary" disabled={busy} onClick={() => run(() => api(`/bookings/${hold.id}/cancel`, { method: 'POST' }))}>Release hold</button>
        </div>
      )}
      {tenant && !beds.data?.length && <p className="muted">No beds are free at this hospital right now.</p>}
      <div className="beds">
        {beds.data?.map((b) => (
          <button key={b.id} className="bed" disabled={busy || !!hold}
            onClick={() => run(() => api('/bookings/lock', { method: 'POST', body: { bed_id: b.id } }))}>{b.label}</button>
        ))}
      </div>
      <h3>My reservations</h3>
      <table><tbody>
        {mine.data?.map((b) => <tr key={b.id}><td>Bed #{b.bed_id}</td><td>{b.status.replace('_', ' ').toLowerCase()}</td></tr>)}
      </tbody></table>
    </Panel>
  )
}

function Reports({ live }) {
  const { data, reload } = useData('/reports/mine')
  useEffect(() => { reload() }, [live, reload])
  const { run, error, busy } = useAction(reload)
  const upload = (e) => {
    const file = e.target.files[0]
    if (!file) return
    const form = new FormData()
    form.append('file', file)
    run(() => api('/reports', { method: 'POST', form }))
    e.target.value = ''
  }
  return (
    <Panel title="My medical reports">
      <label className="file">Upload a report (PDF, JPEG, PNG)
        <input type="file" accept=".pdf,.png,.jpg,.jpeg" disabled={busy} onChange={upload} /></label>
      <ErrorLine error={error} />
      <ul className="list">
        {data?.map((r) => (
          <li key={r.id}>
            <span>{r.filename}</span>
            {r.review_status === 'PENDING'
              ? <em className="muted">{r.status === 'FAILED' ? 'Could not be processed' : 'Awaiting clinician review'}</em>
              : <span><RiskBadge value={r.reviewed_risk} /> {r.review_status.toLowerCase()}</span>}
            {r.analysis?.summary && <p>{r.analysis.summary}</p>}
          </li>
        ))}
      </ul>
    </Panel>
  )
}

function Appointments({ live }) {
  const [tenant, setTenant] = useState(null)
  const [doctor, setDoctor] = useState('')
  const [slot, setSlot] = useState('')
  const doctors = useData(tenant ? `/tenants/${tenant}/doctors` : null)
  const mine = useData('/appointments/mine')
  useEffect(() => { mine.reload() }, [live]) // eslint-disable-line react-hooks/exhaustive-deps
  const { run, error, busy } = useAction(mine.reload)
  return (
    <Panel title="Appointments">
      <HospitalPicker value={tenant} onChange={setTenant} />
      <div className="row">
        <label>Doctor<select value={doctor} onChange={(e) => setDoctor(e.target.value)}>
          <option value="">Choose a doctor</option>
          {doctors.data?.map((d) => <option key={d.id} value={d.id}>{d.full_name}</option>)}
        </select></label>
        <label>Time<input type="datetime-local" value={slot} onChange={(e) => setSlot(e.target.value)} /></label>
      </div>
      <button disabled={busy || !doctor || !slot}
        onClick={() => run(() => api('/appointments', { method: 'POST', body: { tenant_id: tenant, doctor_id: Number(doctor), slot_start: slot } }))}>Book appointment</button>
      <ErrorLine error={error} />
      <ul className="list">{mine.data?.map((a) => <li key={a.id}><span>{new Date(a.slot_start).toLocaleString()}</span><em>{a.status.toLowerCase()}</em></li>)}</ul>
    </Panel>
  )
}

function Medicines({ session, live }) {
  const { data, reload } = useData(`/patients/${session.user_id}/prescriptions`)
  useEffect(() => { reload() }, [live, reload])
  return (
    <Panel title="Prescriptions">
      {!data?.length && <p className="muted">No prescriptions yet.</p>}
      <ul className="list">{data?.map((p) => <li key={p.id}><span>{p.medication}</span><em>{p.dosage}</em></li>)}</ul>
    </Panel>
  )
}

function Insurance({ live }) {
  const policies = useData('/insurance/policies')
  const claims = useData('/insurance/claims/mine')
  const [form, setForm] = useState({ payer: '', member_number: '', valid_until: '' })
  const [claim, setClaim] = useState({ policy_id: '', amount: '' })
  const [tenant, setTenant] = useState(null)
  useEffect(() => { claims.reload() }, [live]) // eslint-disable-line react-hooks/exhaustive-deps
  const after = useCallback(() => { policies.reload(); claims.reload() }, [policies, claims])
  const { run, error, busy } = useAction(after)
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value })
  return (
    <Panel title="Insurance">
      <div className="row">
        <label>Payer<input value={form.payer} onChange={set('payer')} /></label>
        <label>Member number<input value={form.member_number} onChange={set('member_number')} /></label>
        <label>Valid until<input type="date" value={form.valid_until} onChange={set('valid_until')} /></label>
      </div>
      <button disabled={busy || !form.payer || !form.member_number || !form.valid_until}
        onClick={() => run(() => api('/insurance/policies', { method: 'POST', body: form }))}>Add policy</button>
      <h3>Submit a claim</h3>
      <HospitalPicker value={tenant} onChange={setTenant} />
      <div className="row">
        <label>Policy<select value={claim.policy_id} onChange={(e) => setClaim({ ...claim, policy_id: e.target.value })}>
          <option value="">Choose a policy</option>
          {policies.data?.map((p) => <option key={p.id} value={p.id}>{p.payer}</option>)}
        </select></label>
        <label>Amount<input type="number" min="0" value={claim.amount} onChange={(e) => setClaim({ ...claim, amount: e.target.value })} /></label>
      </div>
      <button disabled={busy || !tenant || !claim.policy_id || !claim.amount}
        onClick={() => run(() => api('/insurance/claims', { method: 'POST', body: { tenant_id: tenant, policy_id: Number(claim.policy_id), amount: Number(claim.amount) } }))}>Submit claim</button>
      <ErrorLine error={error} />
      <ul className="list">{claims.data?.map((c) => <li key={c.id}><span>{c.amount}</span><em>{c.status.toLowerCase()}</em></li>)}</ul>
    </Panel>
  )
}

export function PatientDashboard({ session, live }) {
  return (
    <>
      <BedBooking live={live} />
      <Reports live={live} />
      <Appointments live={live} />
      <Medicines session={session} live={live} />
      <Insurance live={live} />
    </>
  )
}
