// Closed-loop workload for the backend. LLM processing is off: this measures the HIS paths.
// Mix approximates browsing-heavy use: bed and hospital reads dominate, writes are the booking path.
import http from 'k6/http'
import { sleep } from 'k6'
import { SharedArray } from 'k6/data'

const data = new SharedArray('fx', () => [JSON.parse(open(__ENV.FIXTURE))])[0]
http.setResponseCallback(http.expectedStatuses({ min: 200, max: 299 }, 409)) // a lost bed race is a normal outcome

export const options = {
  scenarios: { load: { executor: 'ramping-vus', startVUs: 0, stages: [{ duration: '15s', target: Number(__ENV.VUS) }, { duration: __ENV.DURATION, target: Number(__ENV.VUS) }], gracefulRampDown: '5s' } },
  summaryTrendStats: ['med', 'p(95)', 'p(99)', 'avg', 'max'],
  discardResponseBodies: false,
}

const base = () => data.bases[__VU % data.bases.length]
const pick = (a) => a[Math.floor(Math.random() * a.length)]

export default function () {
  const p = pick(data.patients)
  const t = pick(data.tenants)
  const auth = { headers: { Authorization: `Bearer ${p.token}`, 'Content-Type': 'application/json' } }
  const staff = { headers: { Authorization: `Bearer ${t.staff_token}` } }
  const x = Math.random()
  if (x < 0.30) http.get(`${base()}/api/tenants/${t.id}/beds?status=AVAILABLE&limit=20`, auth)
  else if (x < 0.45) http.get(`${base()}/api/tenants?state=IN&limit=50`, auth)
  else if (x < 0.60) http.get(`${base()}/api/tenants/${t.id}/availability`, auth)
  else if (x < 0.70) http.get(`${base()}/api/reports/mine`, auth)
  else if (x < 0.80) http.get(`${base()}/api/tenants/${t.id}/inventory?limit=20`, staff)
  else if (x < 0.90) http.get(`${base()}/api/notifications?limit=20`, auth)
  else {
    // Booking path: list, hold, cancel, so that beds keep circulating through the run.
    const beds = http.get(`${base()}/api/tenants/${t.id}/beds?status=AVAILABLE&limit=20`, auth)
    const list = beds.status === 200 ? beds.json() : []
    if (list.length) {
      const r = http.post(`${base()}/api/bookings/lock`, JSON.stringify({ bed_id: pick(list).id }), auth)
      if (r.status === 201) http.post(`${base()}/api/bookings/${r.json().id}/cancel`, null, auth)
    }
  }
  sleep(Number(__ENV.THINK) * Math.random() * 2)
}
