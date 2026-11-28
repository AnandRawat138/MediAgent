const KEY = 'mediagent.session'

export function loadSession() {
  try {
    return JSON.parse(localStorage.getItem(KEY))
  } catch {
    return null
  }
}

export function saveSession(session) {
  try {
    if (session) localStorage.setItem(KEY, JSON.stringify(session))
    else localStorage.removeItem(KEY)
  } catch {
    // Private windows may block storage; the session then lasts for this page only.
  }
}

let session = loadSession()
export const setApiSession = (value) => { session = value }

export async function refresh() {
  if (!session?.refresh_token) return false
  const res = await fetch('/api/auth/refresh', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ refresh_token: session.refresh_token }),
  })
  if (!res.ok) return false
  session = { ...session, access_token: (await res.json()).access_token }
  saveSession(session)
  return true
}

export async function api(path, { method = 'GET', body, form } = {}, retried = false) {
  const headers = {}
  if (session?.access_token) headers.Authorization = `Bearer ${session.access_token}`
  if (body) headers['Content-Type'] = 'application/json'
  const res = await fetch(path.startsWith('/fhir') ? path : `/api${path}`, {
    method, headers, body: form ?? (body ? JSON.stringify(body) : undefined),
  })
  if (res.status === 401 && !retried && (await refresh())) return api(path, { method, body, form }, true)
  if (res.status === 204) return null
  const data = await res.json().catch(() => ({}))
  if (!res.ok) {
    const detail = typeof data.detail === 'string' ? data.detail : `Request failed (${res.status})`
    throw new Error(detail)
  }
  return data
}

export const socketUrl = () =>
  `${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/api/ws?token=${session?.access_token}`
