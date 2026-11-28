import React, { useCallback, useEffect, useState } from 'react'
import { api, loadSession, refresh, saveSession, setApiSession, socketUrl } from './api.js'
import { Login, Panel, RISK, RiskBadge, useData } from './ui.jsx'
import { DoctorDashboard } from './doctor.jsx'
import { PatientDashboard } from './patient.jsx'
import { AdminDashboard, StaffDashboard } from './hospital.jsx'

function Notifications({ live }) {
  const { data, reload } = useData('/notifications?limit=20')
  useEffect(() => { reload() }, [live, reload])
  return (
    <Panel title="Notifications">
      {!data?.length && <p className="muted">Nothing yet. Updates appear here as they happen.</p>}
      <ul className="list">
        {data?.map((n) => <li key={n.id}><span>{n.message}</span><time>{new Date(n.ts).toLocaleTimeString()}</time></li>)}
      </ul>
    </Panel>
  )
}

const TITLES = { PATIENT: 'Patient', DOCTOR: 'Doctor', STAFF: 'Hospital staff', HOSPITAL_ADMIN: 'Hospital administrator', SYSTEM_ADMIN: 'System administrator' }

export default function App() {
  const [session, setSession] = useState(loadSession)
  const [live, setLive] = useState(0)
  const [toast, setToast] = useState(null)

  const signIn = useCallback((value) => { saveSession(value); setApiSession(value); setSession(value) }, [])
  const signOut = useCallback(() => { saveSession(null); setApiSession(null); setSession(null) }, [])

  useEffect(() => {
    if (!session) return undefined
    let socket
    let closed = false
    let retry
    const connect = () => {
      socket = new WebSocket(socketUrl())
      socket.onmessage = (e) => {
        const m = JSON.parse(e.data)
        setToast(m.message)
        setLive((n) => n + 1)
      }
      socket.onclose = async (e) => {
        if (closed) return
        // An expired access token closes the socket with 4401: refresh once, else sign out.
        if (e.code === 4401 && !(await refresh())) { signOut(); return }
        retry = setTimeout(connect, e.code === 4401 ? 0 : 3000)
      }
    }
    connect()
    return () => { closed = true; clearTimeout(retry); socket?.close() }
  }, [session, signOut])

  useEffect(() => {
    if (!toast) return undefined
    const t = setTimeout(() => setToast(null), 5000)
    return () => clearTimeout(t)
  }, [toast])

  if (!session) return <Login onSignIn={signIn} />
  const Dashboard = { PATIENT: PatientDashboard, DOCTOR: DoctorDashboard, STAFF: StaffDashboard, HOSPITAL_ADMIN: AdminDashboard, SYSTEM_ADMIN: AdminDashboard }[session.role]
  return (
    <div className="app">
      <header>
        <strong>MediAgent</strong>
        <span className="muted">{session.full_name} · {TITLES[session.role]}</span>
        <button className="link" onClick={signOut}>Sign out</button>
      </header>
      <main>
        <Dashboard session={session} live={live} />
        <Notifications live={live} />
      </main>
      {toast && <div className="toast" role="status">{toast}</div>}
    </div>
  )
}

export { RISK, RiskBadge, api }
