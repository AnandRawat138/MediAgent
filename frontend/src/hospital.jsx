import React, { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'
import { ErrorLine, HospitalPicker, Panel, useAction, useData } from './ui.jsx'

function Capacity({ tenant, live }) {
  const availability = useData(`/tenants/${tenant}/availability`)
  const wards = useData(`/tenants/${tenant}/wards`)
  const bookings = useData(`/tenants/${tenant}/bookings?limit=20`)
  const [label, setLabel] = useState('')
  useEffect(() => { availability.reload(); bookings.reload() }, [live]) // eslint-disable-line react-hooks/exhaustive-deps
  const after = useCallback(() => { availability.reload(); bookings.reload() }, [availability, bookings])
  const { run, error, busy } = useAction(after)
  return (
    <Panel title="Beds" wide>
      <div className="stats">
        {Object.entries(availability.data?.counts ?? {}).map(([k, v]) => <div key={k}><b>{v}</b><span>{k.replace('_', ' ').toLowerCase()}</span></div>)}
      </div>
      <div className="row">
        <label>New bed label<input value={label} onChange={(e) => setLabel(e.target.value)} /></label>
        <button disabled={busy || !label || !wards.data?.length}
          onClick={() => run(() => api(`/tenants/${tenant}/beds`, { method: 'POST', body: { ward_id: wards.data[0].id, label } }))}>Add bed</button>
      </div>
      <ErrorLine error={error} />
      <h3>Recent reservations</h3>
      <table>
        <thead><tr><th>Bed</th><th>Patient</th><th>Status</th><th /></tr></thead>
        <tbody>
          {bookings.data?.map((b) => (
            <tr key={b.id}>
              <td>#{b.bed_id}</td><td>#{b.patient_id}</td><td>{b.status.replace('_', ' ').toLowerCase()}</td>
              <td>{b.status === 'CONFIRMED' && <button className="secondary" disabled={busy} onClick={() => run(() => api(`/bookings/${b.id}/release`, { method: 'POST' }))}>Release</button>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  )
}

function Inventory({ tenant, live }) {
  const [q, setQ] = useState('')
  const { data, error, reload } = useData(`/tenants/${tenant}/inventory?limit=25${q ? `&q=${encodeURIComponent(q)}` : ''}`)
  useEffect(() => { reload() }, [live, reload])
  return (
    <Panel title="Medicine inventory">
      <label>Search by generic name<input value={q} onChange={(e) => setQ(e.target.value)} /></label>
      <ErrorLine error={error} />
      <table>
        <thead><tr><th>Medicine</th><th>Form</th><th>Stock</th></tr></thead>
        <tbody>{data?.map((i) => <tr key={i.id}><td>{i.generic_name}</td><td>{i.dosage_form}</td><td>{i.quantity}</td></tr>)}</tbody>
      </table>
    </Panel>
  )
}

function Claims({ tenant, live }) {
  const { data, error, reload } = useData(`/tenants/${tenant}/insurance/claims`)
  useEffect(() => { reload() }, [live, reload])
  const action = useAction(reload)
  const decide = (id, approve) => action.run(() => api(`/insurance/claims/${id}/decision`, { method: 'POST', body: { approve } }))
  return (
    <Panel title="Insurance claims">
      <ErrorLine error={error || action.error} />
      {!data?.length && <p className="muted">No claims submitted.</p>}
      <ul className="list">
        {data?.map((c) => (
          <li key={c.id}>
            <span>Claim #{c.id}: {c.amount}</span>
            {c.status === 'SUBMITTED'
              ? <span><button onClick={() => decide(c.id, true)}>Approve</button> <button className="danger" onClick={() => decide(c.id, false)}>Reject</button></span>
              : <em>{c.status.toLowerCase()}</em>}
          </li>
        ))}
      </ul>
    </Panel>
  )
}

function Care({ tenant }) {
  const [patient, setPatient] = useState('')
  const { data, reload } = useData(`/tenants/${tenant}/patients`)
  const { run, error, busy } = useAction(reload)
  return (
    <Panel title="Patients in this hospital's care">
      <p className="muted">Clinicians here can open a patient's records only after the patient is added.</p>
      <div className="row">
        <label>Patient ID<input inputMode="numeric" value={patient} onChange={(e) => setPatient(e.target.value)} /></label>
        <button disabled={busy || !patient} onClick={() => run(() => api('/care-relationships', { method: 'POST', body: { patient_id: Number(patient), tenant_id: tenant } }))}>Add patient</button>
      </div>
      <ErrorLine error={error} />
      <p className="muted">{data?.length ?? 0} patients shown.</p>
    </Panel>
  )
}

export function StaffDashboard({ session, live }) {
  const t = session.tenant_id
  return (
    <>
      <Capacity tenant={t} live={live} />
      <Inventory tenant={t} live={live} />
      <Claims tenant={t} live={live} />
      <Care tenant={t} />
    </>
  )
}

function StaffManagement({ tenant }) {
  const { data, error, reload } = useData(`/tenants/${tenant}/staff`)
  const [form, setForm] = useState({ email: '', full_name: '', password: '', role: 'STAFF' })
  const action = useAction(reload)
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value })
  return (
    <Panel title="Staff" wide>
      <div className="row">
        <label>Name<input value={form.full_name} onChange={set('full_name')} /></label>
        <label>Email<input type="email" value={form.email} onChange={set('email')} /></label>
        <label>Temporary password<input type="password" minLength={8} value={form.password} onChange={set('password')} /></label>
        <label>Role<select value={form.role} onChange={set('role')}>
          <option value="STAFF">Staff</option><option value="DOCTOR">Doctor</option><option value="HOSPITAL_ADMIN">Administrator</option>
        </select></label>
        <button disabled={action.busy || !form.email || !form.full_name || form.password.length < 8}
          onClick={() => action.run(() => api('/staff', { method: 'POST', body: { ...form, tenant_id: tenant } }))}>Add staff member</button>
      </div>
      <ErrorLine error={error || action.error} />
      <table>
        <thead><tr><th>Name</th><th>Email</th><th>Role</th></tr></thead>
        <tbody>{data?.map((u) => <tr key={u.id}><td>{u.full_name}</td><td>{u.email}</td><td>{u.role}</td></tr>)}</tbody>
      </table>
    </Panel>
  )
}

function AuditTrail({ tenant, live }) {
  const { data, error, reload } = useData(`/tenants/${tenant}/audit-logs?limit=30`)
  useEffect(() => { reload() }, [live, reload])
  return (
    <Panel title="Audit log" wide>
      <ErrorLine error={error} />
      <table>
        <thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Detail</th></tr></thead>
        <tbody>{data?.map((a) => <tr key={a.id}><td>{new Date(`${a.ts}Z`).toLocaleString()}</td><td>#{a.actor_id}</td><td>{a.action}</td><td>{a.detail}</td></tr>)}</tbody>
      </table>
    </Panel>
  )
}

export function AdminDashboard({ session, live }) {
  const [picked, setPicked] = useState(null)
  const tenant = session.tenant_id ?? picked
  return (
    <>
      {!session.tenant_id && <Panel title="Hospital" wide><HospitalPicker value={picked} onChange={setPicked} /></Panel>}
      {tenant && <>
        <Capacity tenant={tenant} live={live} />
        <StaffManagement tenant={tenant} />
        <AuditTrail tenant={tenant} live={live} />
      </>}
    </>
  )
}
