import React, { useCallback, useEffect, useState } from 'react'
import { api } from './api.js'

export const RISK = ['R0 routine', 'R1 low', 'R2 moderate', 'R3 high']

export function RiskBadge({ value }) {
  if (value === null || value === undefined || value < 0) return null
  return <span className={`badge risk${value}`}>{RISK[value]}</span>
}

export function Panel({ title, children, wide }) {
  return <section className={wide ? 'panel wide' : 'panel'}><h2>{title}</h2>{children}</section>
}

export function ErrorLine({ error }) {
  return error ? <p className="error" role="alert">{error}</p> : null
}

export function useData(path) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const reload = useCallback(() => {
    if (!path) return Promise.resolve()
    return api(path).then((d) => { setData(d); setError(null) }).catch((e) => setError(e.message))
  }, [path])
  useEffect(() => { reload() }, [reload])
  return { data, error, reload }
}

export function useAction(after) {
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)
  const run = useCallback(async (fn) => {
    setBusy(true)
    setError(null)
    try {
      const out = await fn()
      after?.(out)
      return out
    } catch (e) {
      setError(e.message)
      return null
    } finally {
      setBusy(false)
    }
  }, [after])
  return { run, error, busy }
}

export function HospitalPicker({ value, onChange }) {
  const [q, setQ] = useState('')
  const { data } = useData(`/tenants?limit=200${q ? `&q=${encodeURIComponent(q)}` : ''}`)
  return (
    <div className="row">
      <label>Search hospitals<input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Name" /></label>
      <label>Hospital
        <select value={value ?? ''} onChange={(e) => onChange(e.target.value ? Number(e.target.value) : null)}>
          <option value="">Choose a hospital</option>
          {data?.map((t) => <option key={t.id} value={t.id}>{t.name} ({t.city})</option>)}
        </select>
      </label>
    </div>
  )
}

export function Login({ onSignIn }) {
  const [mode, setMode] = useState('login')
  const [form, setForm] = useState({ email: '', password: '', full_name: '' })
  const { run, error, busy } = useAction(onSignIn)
  const set = (k) => (e) => setForm({ ...form, [k]: e.target.value })
  const submit = (e) => {
    e.preventDefault()
    run(() => api(mode === 'login' ? '/auth/login' : '/auth/register', { method: 'POST', body: form }))
  }
  return (
    <div className="login">
      <form className="panel" onSubmit={submit}>
        <h1>MediAgent</h1>
        <p className="muted">Hospital information system prototype. AI output is decision support and needs clinician review.</p>
        {mode === 'register' && <label>Full name<input required value={form.full_name} onChange={set('full_name')} /></label>}
        <label>Email<input required type="email" autoComplete="username" value={form.email} onChange={set('email')} /></label>
        <label>Password<input required type="password" minLength={8} autoComplete="current-password" value={form.password} onChange={set('password')} /></label>
        <ErrorLine error={error} />
        <button disabled={busy}>{mode === 'login' ? 'Sign in' : 'Create patient account'}</button>
        <button type="button" className="link" onClick={() => setMode(mode === 'login' ? 'register' : 'login')}>
          {mode === 'login' ? 'New patient? Create an account' : 'Have an account? Sign in'}
        </button>
      </form>
    </div>
  )
}
