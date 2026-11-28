// Concurrent reservation driver. Each VU is one patient, running the protocol once; all start together.
import http from 'k6/http'
import { sleep } from 'k6'
import { Counter, Trend } from 'k6/metrics'
import { SharedArray } from 'k6/data'

const fx = new SharedArray('fx', () => [JSON.parse(open(__ENV.FIXTURE))])[0]
http.setResponseCallback(http.expectedStatuses({ min: 200, max: 299 }, 409))

const lockMs = new Trend('lock_acquire_ms')
const holdLatency = new Trend('hold_latency_ms')
const confirmLatency = new Trend('confirm_latency_ms')
const totalLatency = new Trend('protocol_latency_ms')
const holds = new Counter('holds_taken')
const confirms = new Counter('confirms_ok')
const lost = new Counter('lost_race')
const noBeds = new Counter('no_beds')
const errors = new Counter('server_errors')
const connRetries = new Counter('connection_retries')

// A burst can overflow the operating system's listen queue. A real client retries a refused
// connection, so this does too, and the retries are counted and reported.
function request(method, url, body, params) {
  for (let i = 0; ; i++) {
    const r = http.request(method, url, body, params)
    if (r.status !== 0 || i >= 30) return r
    connRetries.add(1)
    sleep(0.1 + Math.random() * 0.4)
  }
}

const base = () => fx.bases[__VU % fx.bases.length]

export const options = {
  scenarios: { burst: { executor: 'per-vu-iterations', vus: fx.patients.length, iterations: 1, maxDuration: '10m' } },
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'avg', 'max', 'count'],
  setupTimeout: '60s',
}

const chooseWeighted = (pool) => {
  let x = Math.random() * pool.total
  for (const t of pool.tenants) {
    x -= t.free
    if (x <= 0) return t
  }
  return pool.tenants[pool.tenants.length - 1]
}
const pick = (a) => a[Math.floor(Math.random() * a.length)]

function tryLock(bedId, params, start) {
  const r = request('POST', `${base()}/api/bookings/lock`, JSON.stringify({ bed_id: bedId }), params)
  if (r.status === 201) {
    const b = r.json()
    holds.add(1)
    if (b.lock_ms !== null) lockMs.add(b.lock_ms)
    holdLatency.add(Date.now() - start)
    const t = Date.now()
    const c = request('POST', `${base()}/api/bookings/${b.id}/confirm`, null, params)
    confirmLatency.add(Date.now() - t)
    if (c.status === 200) confirms.add(1)
    else if (c.status >= 500 || c.status === 0) errors.add(1)
    return 'held'
  }
  if (r.status === 409) { lost.add(1); return 'lost' }
  errors.add(1)
  return 'error'
}

export default function () {
  const token = fx.patients[(__VU - 1) % fx.patients.length]
  const params = { headers: { Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, timeout: '180s' }
  const start = Date.now()
  if (fx.workload === 'hot') {
    tryLock(pick(fx.hot_beds), params, start)
  } else {
    let tenant = chooseWeighted(fx.pool)
    for (let i = 0; i < 5; i++) {
      const res = request('GET', `${base()}/api/tenants/${tenant.id}/beds?status=AVAILABLE&limit=30`, null, params)
      const beds = res.status === 200 ? res.json() : []
      if (res.status >= 500 || res.status === 0) errors.add(1)
      if (!beds.length) { noBeds.add(1); tenant = chooseWeighted(fx.pool); continue }
      if (tryLock(pick(beds).id, params, start) !== 'lost') break
    }
  }
  totalLatency.add(Date.now() - start)
}
